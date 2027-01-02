"""v3.4.0 CAL — tests for calendar.py's RoombaScheduleCalendar."""
from __future__ import annotations

from tests.config_entries import make_entry
from tests.conftest import hass_mock
from tests.entities import built
import datetime

from unittest.mock import AsyncMock, MagicMock

import pytest
from freezegun import freeze_time
import datetime as dt
import asyncio
from types import SimpleNamespace
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util
from hypothesis import given, strategies as st
from roombapy_prime.models import Schedule
from custom_components.roomba_plus import calendar as cal, schedule_actions
from tests.classic_schedules import SchedulingRobot, data_of, quick_robot  # noqa: F401
from tests.clients import classic_client, prime_client
from tests.runtime_data import runtime_data
from tests.prime_household import SchedulingPrime, prime_schedule
from tests.replay import Replay, smart_map
from tests.robot_maps import rooms_of


def _make_calendar(vacuum_state: dict | None = None, config_entry=None):
    """Minimal RoombaScheduleCalendar — bypasses IRobotEntity.__init__
    (no roombapy/device-registry setup needed for these tests), same
    pattern as other platform test files in this suite."""
    from custom_components.roomba_plus.calendar import RoombaScheduleCalendar

    cal = built(RoombaScheduleCalendar)
    cal._blid = "TESTBLID"
    cal.vacuum_state = vacuum_state or {}
    if config_entry is None:
        config_entry = make_entry()
        config_entry.options = {}
    cal._config_entry = config_entry
    return cal


class TestAsyncSetupEntry:
    @pytest.mark.asyncio
    async def test_always_creates_exactly_one_entity(self):
        """CAL plan §3 decision: unconditional, no capability gate —
        unlike image.py's Platform.IMAGE."""
        from custom_components.roomba_plus.calendar import async_setup_entry

        hass = hass_mock()
        config_entry = make_entry()
        config_entry.options = {}
        config_entry.runtime_data.roomba = classic_client()
        config_entry.runtime_data.blid = "TESTBLID"
        added: list = []

        def _capture(entities):
            added.extend(entities)

        await async_setup_entry(hass, config_entry, _capture)

        assert len(added) == 1
        from custom_components.roomba_plus.calendar import RoombaScheduleCalendar
        assert isinstance(added[0], RoombaScheduleCalendar)


class TestUniqueId:
    def test_unique_id_follows_convention(self):
        cal = _make_calendar()
        cal._attr_unique_id = f"{cal.robot_unique_id}_schedule"
        assert cal._attr_unique_id == "roomba_plus_TESTBLID_schedule"


class TestEventProperty:
    def test_no_schedule_returns_none(self):
        cal = _make_calendar({})
        assert cal.event is None

    def test_returns_next_upcoming_event(self):
        state = {
            "cleanSchedule2": [
                {"enabled": True, "start": {"hour": 9, "min": 0, "day": [2]}},  # Tue
            ],
        }
        cal = _make_calendar(state)
        with freeze_time("2026-07-06 08:00:00"):  # Monday 2026-07-06, 08:00 UTC
            event = cal.event
        assert event is not None
        assert event.start.weekday() == 1  # Tuesday
        assert event.start.hour == 9
        assert event.summary == "Cleaning"
        assert "Estimated" in event.description

    def test_a_running_occurrence_is_the_event(self):
        """A running occurrence is the event: Home Assistant shows the calendar as on
        while `event` covers now. A "next clean" sensor is different, it looks only
        ahead."""
        state = {
            "cleanSchedule2": [
                {"enabled": True, "start": {"hour": 8, "min": 0, "day": [2]}},  # Tue 08:00
            ],
        }
        cal = _make_calendar(state)

        with freeze_time("2026-07-07 08:30:00"):  # half an hour in
            event = cal.event

        assert event is not None
        assert event.start == datetime.datetime(
            2026, 7, 7, 8, 0, tzinfo=datetime.timezone.utc
        )

    def test_the_next_one_is_returned_when_nothing_is_running(self):
        """The other half: outside any occurrence, the upcoming one."""
        state = {
            "cleanSchedule2": [
                {"enabled": True, "start": {"hour": 8, "min": 0, "day": [2]}},
            ],
        }
        cal = _make_calendar(state)

        with freeze_time("2026-07-07 10:00:00"):  # an hour after it ended
            event = cal.event

        assert event is not None
        assert event.start > datetime.datetime(
            2026, 7, 7, 8, 0, tzinfo=datetime.timezone.utc
        )

    def test_disabled_schedule_entries_produce_no_event(self):
        state = {
            "cleanSchedule2": [
                {"enabled": False, "start": {"hour": 9, "min": 0, "day": [2]}},
            ],
        }
        cal = _make_calendar(state)
        with freeze_time("2026-07-06 08:00:00"):
            assert cal.event is None


class TestAsyncGetEvents:
    @pytest.mark.asyncio
    async def test_returns_all_occurrences_in_range(self):
        state = {
            "cleanSchedule2": [
                {"enabled": True, "start": {"hour": 9, "min": 0, "day": [2, 5]}},  # Tue+Fri
            ],
        }
        cal = _make_calendar(state)
        start = datetime.datetime(2026, 7, 6, 0, 0, tzinfo=datetime.timezone.utc)  # Monday
        end = start + datetime.timedelta(weeks=1)
        events = await cal.async_get_events(MagicMock(), start, end)
        assert len(events) == 2
        weekdays = sorted(e.start.weekday() for e in events)
        assert weekdays == [1, 4]  # Tuesday, Friday

    @pytest.mark.asyncio
    async def test_empty_schedule_returns_empty_list(self):
        cal = _make_calendar({})
        start = datetime.datetime(2026, 7, 6, tzinfo=datetime.timezone.utc)
        end = start + datetime.timedelta(weeks=1)
        events = await cal.async_get_events(MagicMock(), start, end)
        assert events == []

    @pytest.mark.asyncio
    async def test_events_have_placeholder_duration(self):
        from custom_components.roomba_plus.schedule_parser import (
            DEFAULT_EVENT_DURATION,
        )
        state = {
            "cleanSchedule2": [
                {"enabled": True, "start": {"hour": 9, "min": 0, "day": [2]}},
            ],
        }
        cal = _make_calendar(state)
        start = datetime.datetime(2026, 7, 6, tzinfo=datetime.timezone.utc)
        end = start + datetime.timedelta(weeks=1)
        events = await cal.async_get_events(MagicMock(), start, end)
        assert events[0].end - events[0].start == DEFAULT_EVENT_DURATION

    @pytest.mark.asyncio
    async def test_prefers_schedule2_over_legacy(self):
        """Same precedence as sensor.*_next_clean and schedule_parser.py's
        parse_schedule_occurrences()."""
        state = {
            "cleanSchedule2": [
                {"enabled": True, "start": {"hour": 9, "min": 0, "day": [2]}},
            ],
            "cleanSchedule": {
                "cycle": ["none"] * 7, "h": [0] * 7, "m": [0] * 7,
            },
        }
        cal = _make_calendar(state)
        start = datetime.datetime(2026, 7, 6, tzinfo=datetime.timezone.utc)
        end = start + datetime.timedelta(weeks=1)
        events = await cal.async_get_events(MagicMock(), start, end)
        assert len(events) == 1
        assert events[0].start.hour == 9


class TestNewStateFilter:
    def test_true_for_schedule2_update(self):
        cal = _make_calendar()
        assert cal.new_state_filter({"cleanSchedule2": []}) is True

    def test_true_for_legacy_schedule_update(self):
        cal = _make_calendar()
        assert cal.new_state_filter({"cleanSchedule": {}}) is True

    def test_false_for_unrelated_update(self):
        cal = _make_calendar()
        assert cal.new_state_filter({"cleanMissionStatus": {}}) is False


class TestZoneLabelsInSummary:
    """REAL UX GAP FOUND AND FIXED: cleanSchedule2 entries carry a
    region reference (cmd.regions) the same way SmartZoneSelect already
    uses to discover known zones -- this was always present but
    discarded here, showing a bare "Cleaning" for every event
    regardless of which zone (if any) it actually targets."""

    @pytest.mark.asyncio
    async def test_smart_tier_entry_with_region_shows_zone_label(self):
        """SMART tier (i/s/j-series): a schedule entry referencing a
        region_id must resolve to its user-assigned label in the
        event summary."""
        state = {
            "cleanSchedule2": [
                {
                    "enabled": True,
                    "start": {"hour": 8, "min": 0, "day": [1]},
                    "cmd": {"regions": [{"region_id": "23", "type": "rid"}]},
                },
            ],
        }
        config_entry = make_entry()
        config_entry.options = {"smart_zone_labels": {"23": "Kitchen"}}
        cal = _make_calendar(state, config_entry=config_entry)
        start = datetime.datetime(2026, 7, 20, tzinfo=datetime.timezone.utc)  # a Monday
        end = start + datetime.timedelta(days=1)

        events = await cal.async_get_events(MagicMock(), start, end)

        assert len(events) == 1
        assert events[0].summary == "Cleaning: Kitchen"

    @pytest.mark.asyncio
    async def test_smart_tier_entry_without_region_shows_plain_summary(self):
        """A SMART-tier entry with no region reference at all means
        "whole house" -- must NOT show a zone label just because the
        tier is capable of having one."""
        state = {
            "cleanSchedule2": [
                {"enabled": True, "start": {"hour": 9, "min": 0, "day": [1]}},
            ],
        }
        cal = _make_calendar(state)
        start = datetime.datetime(2026, 7, 20, tzinfo=datetime.timezone.utc)
        end = start + datetime.timedelta(days=1)

        events = await cal.async_get_events(MagicMock(), start, end)

        assert len(events) == 1
        assert events[0].summary == "Cleaning"

    @pytest.mark.asyncio
    async def test_ephemeral_tier_legacy_schedule_never_shows_zone_label(self):
        """EPHEMERAL tier (legacy cleanSchedule, 900/600-series) has no
        region concept at all (no persistent map) -- must always show
        the plain summary, never attempt zone resolution."""
        state = {
            "cleanSchedule": {"cycle": ["start"] * 7, "h": [8] * 7, "m": [0] * 7},
        }
        config_entry = make_entry()
        config_entry.options = {"smart_zone_labels": {"23": "Kitchen"}}  # irrelevant here
        cal = _make_calendar(state, config_entry=config_entry)
        start = datetime.datetime(2026, 7, 20, tzinfo=datetime.timezone.utc)
        end = start + datetime.timedelta(days=1)

        events = await cal.async_get_events(MagicMock(), start, end)

        assert len(events) == 1
        assert events[0].summary == "Cleaning"

    @pytest.mark.asyncio
    async def test_unlabelled_region_falls_back_to_auto_generated_name(self):
        """A region_id with no user-assigned label yet still shows
        SOMETHING useful (matching SmartZoneSelect's own "Zone {id}"
        fallback), rather than silently omitting it."""
        state = {
            "cleanSchedule2": [
                {
                    "enabled": True,
                    "start": {"hour": 8, "min": 0, "day": [1]},
                    "cmd": {"regions": [{"region_id": "99", "type": "rid"}]},
                },
            ],
        }
        cal = _make_calendar(state)  # no labels configured at all
        start = datetime.datetime(2026, 7, 20, tzinfo=datetime.timezone.utc)
        end = start + datetime.timedelta(days=1)

        events = await cal.async_get_events(MagicMock(), start, end)

        assert len(events) == 1
        assert events[0].summary == "Cleaning: Zone 99"

    @pytest.mark.asyncio
    async def test_multiple_regions_in_one_entry_shows_all_labels(self):
        """cmd.regions is a list -- a single schedule entry CAN target
        more than one zone at once. All of them must appear in the
        summary, not just the first."""
        state = {
            "cleanSchedule2": [
                {
                    "enabled": True,
                    "start": {"hour": 8, "min": 0, "day": [1]},
                    "cmd": {"regions": [
                        {"region_id": "23", "type": "rid"},
                        {"region_id": "24", "type": "rid"},
                    ]},
                },
            ],
        }
        config_entry = make_entry()
        config_entry.options = {
            "smart_zone_labels": {"23": "Kitchen", "24": "Living Room"},
        }
        cal = _make_calendar(state, config_entry=config_entry)
        start = datetime.datetime(2026, 7, 20, tzinfo=datetime.timezone.utc)
        end = start + datetime.timedelta(days=1)

        events = await cal.async_get_events(MagicMock(), start, end)

        assert len(events) == 1
        assert events[0].summary == "Cleaning: Kitchen, Living Room"


class TestRoomNamesFromTheAccount:
    """#296 (@springernetha, S9+): the Classic calendar named rooms
    without the iRobot account's names, so his "Kitchen" was "Zone 23"
    (and with his `cmdStr` entries, not named at all)."""

    @pytest.mark.asyncio
    async def test_a_room_is_called_what_the_account_calls_it(self):
        reported = {"cleanSchedule2": [{
            "enabled": True, "start": {"day": [1], "hour": 8, "min": 0},
            "cmdStr": "{'command': 'start', 'pmap_id': 'map1', "
                      "'regions': [{'region_id': '23', 'type': 'rid'}]}",
        }]}
        robot = SimpleNamespace(master_state={"state": {"reported": reported}})
        account = SimpleNamespace(regions=rooms_of([{"id": "23", "name": "Kitchen"}]), zones=[],
                                  regions_by_pmap={})
        entry = make_entry(entry_id="e1", options={}, title="Robbie", runtime_data=runtime_data(
            roomba=robot, prime_robot=None, cloud_coordinator=account))
        calendar = cal.RoombaScheduleCalendar(robot, "0123456789ABCDEF", entry)
        start = datetime.datetime(2026, 7, 20, tzinfo=datetime.timezone.utc)  # a Monday

        events = await calendar.async_get_events(MagicMock(), start, start + datetime.timedelta(days=1))

        assert [e.summary for e in events] == ["Cleaning: Kitchen"]


def _make_prime_calendar(prime_household_id="hh1", prime_robot=None,
                         schedule_containers=None):
    """A PrimeScheduleCalendar without IRobotEntity.__init__. `schedule_containers`
    feeds PrimeScheduleCoordinator.data, where the calendar reads its schedules:
    parsed HouseholdSchedule objects, not raw dicts."""
    from custom_components.roomba_plus.calendar import PrimeScheduleCalendar

    cal = built(PrimeScheduleCalendar)
    cal._blid = "TESTBLID"
    config_entry = make_entry()
    config_entry.runtime_data.prime_household_id = prime_household_id
    config_entry.runtime_data.prime_robot = prime_robot or MagicMock()
    coordinator = MagicMock()
    coordinator.data = schedule_containers
    config_entry.runtime_data.prime_schedule_coordinator = coordinator
    cal._config_entry = config_entry
    cal._cached_occurrences = []
    cal._cached_room_names = {}
    return cal


class TestPrimeScheduleCalendarFetchOccurrences:
    @pytest.mark.asyncio
    async def test_no_household_id_returns_empty_without_calling_get_schedules(self):
        """No household_id resolved yet (e.g. get_household_id() failed
        during setup) -- must degrade to "no data", never attempt the
        call with None."""
        cal = _make_prime_calendar(prime_household_id=None)
        cal._config_entry.runtime_data.prime_rest = prime_client()

        result = await cal._fetch_occurrences(
            datetime.datetime(2026, 7, 20), datetime.datetime(2026, 7, 27)
        )

        assert result == []
        cal._config_entry.runtime_data.prime_rest.get_schedules.assert_not_called()

    @pytest.mark.asyncio
    async def test_get_schedules_failure_returns_empty_not_raises(self):
        prime_robot = prime_client()
        prime_robot.get_schedules = AsyncMock(side_effect=RuntimeError("simulated"))
        cal = _make_prime_calendar(prime_robot=prime_robot)

        result = await cal._fetch_occurrences(
            datetime.datetime(2026, 7, 20), datetime.datetime(2026, 7, 27)
        )

        assert result == []

    @pytest.mark.asyncio
    async def test_successful_fetch_parses_real_schedules(self):
        """Uses the REAL confirmed response shape: SchedulesResponse.
        household_schedules -> list[SchedulesList], each with its own
        .schedules -> list[dict] (raw dicts, parsed here via
        HouseholdSchedule.from_json() -- not already-parsed
        HouseholdSchedule instances, which an earlier, incorrect
        version of both this test and the code it exercises assumed)."""
        schedule_raw = {
            "schedule_id": "hs1",
            "options": {
                "name": "Kitchen",
                "enabled": True,
                "deleted": False,
                "frequency": "WEEKLY",
                "start": {"day": [2], "hour": 8, "min": 0},
                "commands": [{"regions": [{"region_id": "23", "type": "rid"}]}],
            },
        }
        from roombapy_prime.models.schedules_dnd import HouseholdSchedule

        prime_robot = prime_client()
        cal = _make_prime_calendar(
            prime_robot=prime_robot,
            schedule_containers=[("hs1", [HouseholdSchedule.from_json(schedule_raw)])],
        )

        result = await cal._fetch_occurrences(
            datetime.datetime(2026, 7, 20), datetime.datetime(2026, 7, 27)
        )

        assert len(result) == 1
        # The calendar must not make its own cloud call any more: one
        # fetch for the account, read by the calendar and every schedule
        # switch alike.
        prime_robot.get_schedules.assert_not_called()


class TestPrimeScheduleCalendarRoomNames:
    @pytest.mark.asyncio
    async def test_get_active_map_versions_failure_returns_empty_not_raises(self):
        prime_robot = prime_client()
        prime_robot.get_active_map_versions = AsyncMock(side_effect=RuntimeError("simulated"))
        cal = _make_prime_calendar(prime_robot=prime_robot)

        result = cal._fetch_room_names()

        assert result == {}


class TestPrimeScheduleCalendarAsyncUpdate:
    @pytest.mark.asyncio
    @freeze_time("2026-07-23 16:05:00")
    async def test_fetches_with_start_shifted_back_by_default_event_duration(self):
        """The fetch starts earlier than now: from exactly now, an occurrence that
        began today would be moved a week ahead and never be in the list."""
        from custom_components.roomba_plus.schedule_parser import DEFAULT_EVENT_DURATION

        cal = _make_prime_calendar()
        cal._fetch_room_names = MagicMock(return_value={})
        cal._fetch_occurrences = AsyncMock(return_value=[])

        await cal.async_update()

        called_start, called_end = cal._fetch_occurrences.call_args.args
        expected_start = datetime.datetime(2026, 7, 23, 16, 5, tzinfo=datetime.timezone.utc) - DEFAULT_EVENT_DURATION
        assert called_start == expected_start


class TestPrimeScheduleCalendarEvent:
    def test_event_returns_none_when_no_future_occurrences_cached(self):
        cal = _make_prime_calendar()
        cal._cached_occurrences = []

        assert cal.event is None

    @freeze_time("2026-07-20 00:00:00")
    def test_event_uses_zone_label_from_cached_room_names(self):
        cal = _make_prime_calendar()
        future = datetime.datetime(2026, 7, 21, 8, 0, tzinfo=datetime.timezone.utc)
        cal._cached_occurrences = [
            (future, future + datetime.timedelta(hours=1), ["23"], "Kitchen schedule"),
        ]
        cal._cached_room_names = {"23": "Kitchen"}

        event = cal.event

        assert event is not None
        assert event.summary == "Cleaning: Kitchen"

    @freeze_time("2026-07-20 00:00:00")
    def test_event_falls_back_to_zone_id_label_when_unnamed(self):
        cal = _make_prime_calendar()
        future = datetime.datetime(2026, 7, 21, 8, 0, tzinfo=datetime.timezone.utc)
        cal._cached_occurrences = [
            (future, future + datetime.timedelta(hours=1), ["99"], None),
        ]
        cal._cached_room_names = {}

        event = cal.event

        assert event is not None
        assert event.summary == "Cleaning: Zone 99"

    @freeze_time("2026-07-23 16:05:00")
    def test_event_returns_ongoing_occurrence_not_just_future_ones(self):
        """REAL BUG (this session, chairstacker): a schedule-triggered
        mission was actively running (started 16:05, 15 minutes prior),
        but this calendar showed "Off" throughout -- event() used to
        only ever look for start > now, so an already-started
        occurrence was invisible to it regardless of whether it was
        still ongoing."""
        cal = _make_prime_calendar()
        started = datetime.datetime(2026, 7, 23, 15, 50, tzinfo=datetime.timezone.utc)
        cal._cached_occurrences = [
            (started, started + datetime.timedelta(hours=1), ["5"], "Living room clean"),
        ]
        cal._cached_room_names = {"5": "Living Room"}

        event = cal.event

        assert event is not None
        assert event.summary == "Cleaning: Living Room"

    @freeze_time("2026-07-23 16:05:00")
    def test_event_prefers_ongoing_occurrence_over_a_later_future_one(self):
        cal = _make_prime_calendar()
        started = datetime.datetime(2026, 7, 23, 15, 50, tzinfo=datetime.timezone.utc)
        later = datetime.datetime(2026, 7, 24, 8, 0, tzinfo=datetime.timezone.utc)
        cal._cached_occurrences = [
            (started, started + datetime.timedelta(hours=1), ["5"], "Ongoing"),
            (later, later + datetime.timedelta(hours=1), ["9"], "Tomorrow"),
        ]
        cal._cached_room_names = {}

        event = cal.event

        assert event is not None
        assert event.summary == "Cleaning: Zone 5"

    @freeze_time("2026-07-23 17:30:00")
    def test_event_falls_back_to_future_once_ongoing_occurrence_has_ended(self):
        cal = _make_prime_calendar()
        ended = datetime.datetime(2026, 7, 23, 15, 50, tzinfo=datetime.timezone.utc)
        later = datetime.datetime(2026, 7, 24, 8, 0, tzinfo=datetime.timezone.utc)
        cal._cached_occurrences = [
            (ended, ended + datetime.timedelta(hours=1), ["5"], "Already over"),
            (later, later + datetime.timedelta(hours=1), ["9"], "Tomorrow"),
        ]
        cal._cached_room_names = {}

        event = cal.event

        assert event is not None
        assert event.summary == "Cleaning: Zone 9"


class TestAsyncSetupEntryRoutesByConnectionType:
    @pytest.mark.asyncio
    async def test_cloud_only_creates_prime_schedule_calendar(self):
        from custom_components.roomba_plus.calendar import async_setup_entry
        from custom_components.roomba_plus.models import ConnectionType

        config_entry = make_entry()
        config_entry.options = {}
        config_entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        config_entry.runtime_data.blid = "BLID123"
        added = []

        await async_setup_entry(MagicMock(), config_entry, lambda entities, **kw: added.extend(entities))

        from custom_components.roomba_plus.calendar import PrimeScheduleCalendar
        assert len(added) == 1
        assert isinstance(added[0], PrimeScheduleCalendar)


class TestThePrimeCalendarIsDrivenByTheCoordinator:
    """The coordinator fills the cache behind `event`. IRobotEntity sets
    `_attr_should_poll = False`, so Home Assistant never calls `async_update()` itself
    and the entity would stay off, while the calendar view, which fetches directly,
    looks right."""

    def _calendar(self, containers, occurrences=None):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.calendar import PrimeScheduleCalendar

        entry = make_entry()
        entry.runtime_data.blid = "BLID"
        entry.runtime_data.prime_household_id = "HH"
        coordinator = MagicMock()
        coordinator.data = containers
        listeners: list = []
        coordinator.async_add_listener = MagicMock(
            side_effect=lambda cb: listeners.append(cb) or (lambda: None)
        )
        entry.runtime_data.prime_schedule_coordinator = coordinator

        cal = built(PrimeScheduleCalendar)
        cal._blid = "BLID"
        cal._config_entry = entry
        cal._cached_occurrences = []
        cal._cached_room_names = {}
        cal._fetch_room_names = MagicMock(return_value={})
        return cal, coordinator, listeners

    @pytest.mark.asyncio
    async def test_the_occurrence_cache_is_filled_from_the_coordinator(self):
        """The whole bug in one assertion: this list used to stay empty
        forever."""
        from roombapy_prime.models.schedules_dnd import HouseholdSchedule

        schedule = HouseholdSchedule.from_json({
            "schedule_id": "s1",
            "options": {
                "enabled": True, "name": "W", "frequency": "WEEKLY",
                "start": {"day": [1], "hour": 9, "min": 0},
            },
        })
        cal, _coordinator, _listeners = self._calendar([("c1", [schedule])])

        await cal.async_update()

        assert cal._cached_occurrences

    @pytest.mark.asyncio
    async def test_another_robot_s_schedules_are_not_this_robot_s_cleans(self):
        """Decided 8.12.: robot A's calendar showed robot B's cleans."""
        from roombapy_prime.models.schedules_dnd import HouseholdSchedule

        def schedule(sid, robot, hour):
            return HouseholdSchedule.from_json({"schedule_id": sid, "options": {
                "enabled": True, "name": sid, "frequency": "WEEKLY", "robot_id": robot,
                "start": {"day": [1], "hour": hour, "min": 0},
            }})

        cal, _coordinator, _listeners = self._calendar([("c1", [
            schedule("mine", "BLID", 9), schedule("theirs", "ABCDEF1234567890", 15),
        ])])
        await cal.async_update()
        assert cal._cached_occurrences
        assert {start.hour for start, *_rest in cal._cached_occurrences} == {9}

    @pytest.mark.asyncio
    async def test_it_does_not_poll(self):
        """Not a regression to guard against -- a fact to pin down. If
        someone ever sets this to True, `async_update` starts making
        cloud calls from a polling entity, which
        scripts/check_request_budget.py forbids and should."""
        cal, _c, _l = self._calendar([])

        assert cal.should_poll is False

    @pytest.mark.asyncio
    async def test_a_refresh_recomputes_and_writes_state(self):
        from unittest.mock import AsyncMock, MagicMock

        cal, _coordinator, listeners = self._calendar([])
        cal.hass = hass_mock()
        cal.async_write_ha_state = MagicMock()
        cal._async_recompute = AsyncMock()

        cal._config_entry.async_create_task = MagicMock()
        cal._handle_coordinator_update()

        # On the entry since 4.5.0. The task is created, not awaited
        # here -- close the coroutine so the test does not leave one
        # unawaited.
        cal._config_entry.async_create_task.assert_called_once()
        cal._config_entry.async_create_task.call_args.args[1].close()


class TestAFailedReadDoesNotCostTheCalendarEntity:
    """A schedule that cannot be read leaves an empty calendar, not none: an exception
    in `async_update()` would leave `async_added_to_hass`, and Home Assistant would
    not add the entity."""

    def _calendar(self, update_effect=None):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.calendar import PrimeScheduleCalendar

        entry = make_entry()
        entry.runtime_data.blid = "B"
        coordinator = MagicMock()
        coordinator.data = []
        coordinator.async_add_listener = MagicMock(return_value=lambda: None)
        entry.runtime_data.prime_schedule_coordinator = coordinator

        cal = built(PrimeScheduleCalendar)
        cal._blid = "B"
        cal._config_entry = entry
        cal._cached_occurrences = []
        cal._cached_room_names = {}
        cal.async_on_remove = MagicMock()
        cal.async_write_ha_state = MagicMock()
        cal.async_update = AsyncMock(side_effect=update_effect)
        return cal

    @pytest.mark.asyncio
    async def test_the_entity_is_still_added_when_the_first_read_fails(self):
        from unittest.mock import AsyncMock, patch

        from custom_components.roomba_plus.calendar import PrimeScheduleCalendar

        cal = self._calendar(update_effect=RuntimeError("cloud down"))

        with patch.object(PrimeScheduleCalendar.__mro__[1],
                          "async_added_to_hass", new=AsyncMock()):
            await cal.async_added_to_hass()  # must not raise

        assert cal._cached_occurrences == []

    @pytest.mark.asyncio
    async def test_a_failed_recompute_keeps_the_previous_occurrences(self):
        """It runs in a background task, where an exception would only
        surface as a stray traceback."""
        cal = self._calendar(update_effect=RuntimeError("boom"))
        cal._cached_occurrences = ["previous"]

        await cal._async_recompute()

        assert cal._cached_occurrences == ["previous"]
        cal.async_write_ha_state.assert_not_called()

    async def test_a_recompute_that_worked_is_shown(self):
        cal = self._calendar()
        await cal._async_recompute()
        cal.async_write_ha_state.assert_called_once()


class TestTheEventShowsWhatWasUnderstood:
    """Events are made anew from the schedule on every read, so what was typed as
    "kuche und flur" comes back as "Küche, Flur". The user sees what was understood,
    and an edit starts from labels that parse to the same rooms."""

    _ROOMS = {"13": "Küche", "10": "Flur"}

    def test_the_summary_is_built_from_room_labels(self):
        """Read off the produced event, not out of the source: a summary
        assertion that matches a call expression passes on any spelling
        and fails on a reformat."""
        import datetime as dt

        from custom_components.roomba_plus.calendar import _to_calendar_event

        start = dt.datetime(2026, 8, 6, 9, 0, tzinfo=dt.UTC)
        event = _to_calendar_event(start, start, ["Küche", "Flur"])

        assert "Küche" in event.summary
        assert "Flur" in event.summary

    def test_the_title_an_event_shows_names_the_same_rooms_again(self):
        """Saving an event without a change must not change its rooms."""
        from custom_components.roomba_plus.calendar import _to_calendar_event
        from custom_components.roomba_plus.calendar_rooms import match_rooms

        start = dt_util.now()
        typed = match_rooms("kuche und flur", self._ROOMS)
        shown = _to_calendar_event(start, start, [self._ROOMS[rid] for rid in typed]).summary

        assert len(typed) == 2 and match_rooms(shown, self._ROOMS) == typed


class TestTheCalendarFollowsTheRobotNotOnlyTheSchedule:
    """Two coordinators: the schedules every fifteen minutes, and the status, on which
    on and off depend. With the first alone both edges came up to fifteen minutes
    late."""

    def _added(self, *, status=True, schedule=True):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock, patch

        from custom_components.roomba_plus.calendar import PrimeScheduleCalendar

        cal = built(PrimeScheduleCalendar)
        listened = []

        def _coordinator(tag):
            coordinator = MagicMock()
            coordinator.async_add_listener.side_effect = (
                lambda cb: listened.append(tag) or (lambda: None)
            )
            return coordinator

        cal._config_entry = make_entry(
            runtime_data=runtime_data(
                prime_schedule_coordinator=_coordinator("schedule") if schedule else None,
                prime_status_coordinator=_coordinator("status") if status else None,
            )
        )
        cal.async_on_remove = MagicMock()
        with patch.object(
            type(cal).__mro__[1], "async_added_to_hass", new=AsyncMock()
        ):
            asyncio.run(PrimeScheduleCalendar.async_added_to_hass(cal))
        return listened

    def test_both_coordinators_are_listened_to(self):
        assert set(self._added()) == {"schedule", "status"}

    def test_a_missing_status_coordinator_does_not_stop_the_rest(self):
        """The schedule half still works; only the phase check goes
        blind, which is where this was before."""
        assert self._added(status=False) == ["schedule"]

    def test_without_schedules_there_is_nothing_to_watch_for(self):
        """No schedule coordinator means no occurrences to show, so
        following the robot's phase would answer a question nobody
        asked. The early return is correct and this pins it."""
        assert self._added(schedule=False) == []


class TestAnInterimDockDoesNotEndTheEvent:
    """A robot docks during a mission too, to wash its pad or to recharge. The cycle
    tells it from the end: padWash or charge with cycle=clean is mid-mission, charge
    with cycle=none is finished."""

    def _stopped(self, phase, cycle):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.calendar import PrimeScheduleCalendar

        cal = built(PrimeScheduleCalendar)
        entry = make_entry()
        entry.runtime_data.prime_status_coordinator = MagicMock()
        entry.runtime_data.prime_status_coordinator.data = {
            "ro-currentstate": {
                "cleanMissionStatus": {"phase": phase, "cycle": cycle}
            }
        }
        cal._config_entry = entry
        return cal._robot_has_stopped()

    def test_a_pad_wash_mid_mission_keeps_the_event_open(self):
        """His exact capture."""
        assert self._stopped("padWash", "clean") is False

    def test_charging_mid_mission_keeps_it_open_too(self):
        """A robot that returns to recharge and resumes is still on the
        same mission -- the case that would otherwise look most like
        finishing."""
        assert self._stopped("charge", "clean") is False

    def test_an_idle_cycle_on_the_dock_ends_it(self):
        assert self._stopped("charge", "none") is True

    def test_an_unknown_cycle_does_not_end_it(self):
        """For the same reason an unknown phase does not: ending an
        event on a value nobody has catalogued is worse than ending it
        late."""
        assert self._stopped("charge", "somethingNew") is False

    def test_without_a_cycle_the_phase_still_decides(self):
        """Older payloads, and robots that do not report it."""
        assert self._stopped("charge", None) is True
        assert self._stopped("run", None) is False


class TestEventsCarryAnIdentity:
    """Every event has a uid. Home Assistant hands it back for a delete or an edit,
    and without one neither can be called, although creating works."""

    def test_the_event_builder_accepts_one(self):
        import datetime as dt

        from custom_components.roomba_plus.calendar import _to_calendar_event

        start = dt.datetime(2026, 8, 5, 9, 0, tzinfo=dt.UTC)
        event = _to_calendar_event(start, start, ["Kitchen"], uid="S1")

        assert event.uid == "S1"

    def test_without_one_it_is_none_rather_than_invented(self):
        import datetime as dt

        from custom_components.roomba_plus.calendar import _to_calendar_event

        start = dt.datetime(2026, 8, 5, 9, 0, tzinfo=dt.UTC)

        assert _to_calendar_event(start, start, []).uid is None


class TestPrimeOccurrencesCarryTheScheduleId:

    def test_reading_it_tolerates_the_shorter_classic_tuple(self):
        """Classic occurrences have four fields, Prime five. Widening one
        must not break the other."""
        from custom_components.roomba_plus.calendar import _uid_of

        assert _uid_of((1, 2, [], "name")) is None
        assert _uid_of((1, 2, [], "name", "S1")) == "S1"


class TestTheEventSaysWhatTheMissionWillDo:
    """The iRobot app shows both -- "En profondeur, Aspiration + lavage"
    above the room list -- and a schedule that mops is a different thing
    from one that vacuums over the same rooms.
    """

    def _summary(self, mode=None, rooms=None):
        from custom_components.roomba_plus.calendar import _event_summary

        return _event_summary(rooms if rooms is not None else ["Küche"], mode)

    def test_the_mode_appears_with_the_rooms(self):
        assert self._summary("vacuum, then mop") == (
            "Cleaning (vacuum, then mop): Küche"
        )

    def test_a_whole_house_schedule_still_gets_it(self):
        assert self._summary("mop", rooms=[]) == "Cleaning (mop)"

    def test_without_a_mode_nothing_changes(self):
        """The Classic path carries none, and neither does a Prime
        schedule whose command has no regions."""
        assert self._summary() == "Cleaning: Küche"


class TestOperatingModeLabels:
    """A bitmask in name only here: every value seen in a schedule
    command is a single mode, and the app shows one phrase per mission
    rather than a combination."""

    def _label(self, value):
        from custom_components.roomba_plus.calendar import _mode_label

        return _mode_label(value)

    def test_the_values_seen_in_the_field(self):
        """512 is what @DaRealGuGu's schedule carried, and the app called
        it "Aspiration + lavage"."""
        assert self._label(512) == "vacuum, then mop"
        assert self._label(2) == "vacuum"
        assert self._label(4) == "mop"
        assert self._label(32) == "vacuum and mop together"

    def test_an_unrecognised_mode_is_left_out(self):
        """Silence reads as "we did not recognise this". A guessed label
        would be a wrong claim about what the robot is going to do."""
        assert self._label(1024) is None
        assert self._label(None) is None
        assert self._label("mop") is None


class TestTheCalendarViewIsActuallyFilled:
    """`async_get_events` fills the calendar view. An exception there shows an empty
    calendar and no error, so this method is called here and not only the `event`
    property."""

    async def _events(self, occurrences):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.calendar import PrimeScheduleCalendar

        cal = built(PrimeScheduleCalendar)
        cal._fetch_room_names = MagicMock(return_value={"11": "Kitchen"})
        cal._fetch_occurrences = AsyncMock(return_value=occurrences)
        cal._config_entry = make_entry()
        import datetime as dt

        return await PrimeScheduleCalendar.async_get_events(
            cal, MagicMock(),
            dt.datetime(2026, 8, 1, tzinfo=dt.UTC),
            dt.datetime(2026, 8, 30, tzinfo=dt.UTC),
        )

    def _occurrence(self, *extra):
        import datetime as dt

        start = dt.datetime(2026, 8, 6, 9, 0, tzinfo=dt.UTC)
        return (start, start + dt.timedelta(hours=1), ["11"], "Regular", *extra)

    @pytest.mark.asyncio
    async def test_the_current_six_field_tuple_produces_an_event(self):
        events = await self._events([self._occurrence("S1", 512)])

        assert len(events) == 1
        assert events[0].uid == "S1"
        assert "Kitchen" in events[0].summary

    @pytest.mark.asyncio
    async def test_a_shorter_tuple_still_works(self):
        """Classic occurrences are shorter, and widening one path must
        not break the other."""
        events = await self._events([self._occurrence()])

        assert len(events) == 1
        assert events[0].uid is None

    @pytest.mark.asyncio
    async def test_an_empty_schedule_gives_an_empty_calendar(self):
        assert await self._events([]) == []

    @pytest.mark.asyncio
    async def test_every_occurrence_becomes_an_event(self):
        """The count is the thing: an exception here loses all of them at
        once, which looks like a robot with no schedules."""
        events = await self._events([self._occurrence("S1", 2)] * 4)

        assert len(events) == 4


class TestCalendarSummariesUseEveryNameSource:
    """Summaries take a room's name from the schedule coordinator first and from the
    map bundle where that has none, so a room is not "Zone 10" in the calendar and
    named on the map."""

    def _names(self, coordinator_names, bundle_names):
        from types import SimpleNamespace

        from custom_components.roomba_plus.calendar import PrimeScheduleCalendar

        entity = built(PrimeScheduleCalendar)
        entry = make_entry()
        entry.runtime_data = runtime_data(prime_room_names=bundle_names)
        entity._config_entry = entry
        coordinator = SimpleNamespace(room_names=coordinator_names)
        return PrimeScheduleCalendar._fetch_room_names.__wrapped__(
            entity, coordinator
        ) if hasattr(
            PrimeScheduleCalendar._fetch_room_names, "__wrapped__"
        ) else None

    def test_the_runtime_field_exists(self):
        """The last three times a field like this was used it did not
        exist, and the attribute read as None for ever."""
        import dataclasses

        from custom_components.roomba_plus.models import RoombaData

        names = {f.name for f in dataclasses.fields(RoombaData)}

        assert "prime_room_names" in names


class TestBydayIsReadOnAnEdit:
    """`_days_for_update` keeps the schedule's days unless the edit names others, and
    BYDAY is where it names them."""

    def test_byday_becomes_python_weekdays(self):
        from custom_components.roomba_plus.calendar import (
            _weekdays_from_rrule,
        )

        assert _weekdays_from_rrule("FREQ=WEEKLY;BYDAY=MO,WE") == [0, 2]
        assert _weekdays_from_rrule("FREQ=WEEKLY;BYDAY=SU") == [6]

    def test_no_byday_means_keep_what_is_stored(self):
        """None, not an empty list — an empty list would replace the
        schedule's days with nothing."""
        from custom_components.roomba_plus.calendar import (
            _weekdays_from_rrule,
        )

        assert _weekdays_from_rrule("FREQ=WEEKLY") is None
        assert _weekdays_from_rrule(None) is None

    def test_a_prefixed_byday_still_parses(self):
        """`BYDAY=2TU` is the second Tuesday. The frequency check
        refuses those separately; this must not crash on one."""
        from custom_components.roomba_plus.calendar import (
            _weekdays_from_rrule,
        )

        assert _weekdays_from_rrule("FREQ=MONTHLY;BYDAY=2TU") == [1]


class TestEventsCarryARecurrenceRule:
    """Events carry an `rrule`. Without it Home Assistant treats each occurrence as a
    single event, shows no "repeat on", and never sends a weekday back."""

    @staticmethod
    def _event_on(year, month, day):
        import datetime as dt

        from custom_components.roomba_plus.calendar import _to_calendar_event

        start = dt.datetime(year, month, day, 9, 30, tzinfo=dt.UTC)
        return _to_calendar_event(start, start + dt.timedelta(hours=1), [], uid="S1")

    def test_an_event_states_its_weekday(self):
        # 2026-08-04 is a Tuesday.
        event = self._event_on(2026, 8, 4)

        assert event.rrule is not None
        assert "BYDAY=TU" in event.rrule
        assert "FREQ=WEEKLY" in event.rrule

    def test_the_rule_survives_a_round_trip_through_the_reader(self):
        """The write table and the read table are separate; if they
        disagree, a day written here comes back as a different day --
        which is how this project's weekday conversions have gone
        wrong three times before."""
        import datetime as dt

        from custom_components.roomba_plus.calendar import _weekdays_from_rrule

        # Every weekday, not just one: an off-by-one shows up only at
        # the ends of the table.
        for offset in range(7):
            start = dt.date(2026, 8, 3) + dt.timedelta(days=offset)  # Mon..Sun
            event = self._event_on(start.year, start.month, start.day)
            assert _weekdays_from_rrule(event.rrule) == [start.weekday()], start

    def test_the_two_day_tables_are_mirrors(self):
        """Guards the pair directly, so a change to one that is not
        made to the other fails here rather than in a user's calendar."""
        import inspect

        from custom_components.roomba_plus import calendar as cal

        assert cal._RRULE_DAYS == ("MO", "TU", "WE", "TH", "FR", "SA", "SU")
        # The reader builds its table inline; confirm it by using it.
        for index, abbrev in enumerate(cal._RRULE_DAYS):
            assert cal._weekdays_from_rrule(f"FREQ=WEEKLY;BYDAY={abbrev}") == [index]
        del inspect


# ── The schedule calendar writes to the robot ── A refusal says why and writes nothing;
# an accepted change writes the robot's own format under the key it reports.

async def _classic(robot):
    """The calendar of a set-up Classic robot; None: not connected."""
    data = await data_of(robot)
    c = built(cal.RoombaScheduleCalendar)
    c.vacuum_state = data.roomba.reported if data.roomba else {"cleanSchedule2": []}
    c.hass = hass_mock()
    c._config_entry = make_entry(runtime_data=data)
    return c


def _empty(**kwargs):
    return SchedulingRobot(schedule={"cleanSchedule2": []}, **kwargs)


def _at(day: int, hour: int = 9) -> dt.datetime:
    """A local datetime on the given Python weekday (Mon=0)."""
    from homeassistant.util import dt as dt_util

    base = dt_util.now().replace(hour=hour, minute=30, second=0, microsecond=0)
    return base + dt.timedelta(days=(day - base.weekday()) % 7)


@pytest.mark.usefixtures("quick_robot")
class TestClassicCalendarRefusals:

    @pytest.mark.parametrize("reported", [{}, {"cleanSchedule2": "not a list"}])
    @pytest.mark.asyncio
    async def test_a_robot_without_a_readable_schedule_is_refused(self, reported):
        """A malformed schedule counts as none: refusing beats overwriting
        something the robot holds in a form we do not understand."""
        robot = SchedulingRobot(schedule=reported)
        c = await _classic(robot)
        with pytest.raises(ServiceValidationError):
            await c.async_create_event(dtstart=_at(0), summary="x")
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_a_missing_start_is_refused(self):
        with pytest.raises(ServiceValidationError, match="start time"):
            await (await _classic(_empty())).async_create_event(summary="x")

    @pytest.mark.asyncio
    async def test_an_all_day_event_is_refused(self):
        with pytest.raises(ServiceValidationError, match="All-day"):
            await (await _classic(_empty())).async_create_event(dtstart=dt.date(2026, 9, 21), summary="x")

    @pytest.mark.asyncio
    async def test_without_a_connection_nothing_is_written(self):
        with pytest.raises(ServiceValidationError):
            await (await _classic(None)).async_create_event(dtstart=_at(0), summary="x")

    @pytest.mark.asyncio
    async def test_a_single_occurrence_cannot_be_changed(self):
        with pytest.raises(ServiceValidationError):
            await (await _classic(_empty())).async_update_event("weekday-1", {"dtstart": _at(0)},
                                                recurrence_range="THISEVENT")

    @pytest.mark.asyncio
    async def test_an_unknown_entry_cannot_be_deleted(self):
        with pytest.raises(ServiceValidationError, match="cannot be identified"):
            await (await _classic(_empty())).async_delete_event("something-else")


@pytest.mark.usefixtures("quick_robot")
class TestClassicCalendarWrites:

    @pytest.mark.asyncio
    async def test_a_new_entry_is_written_under_the_modern_key(self):
        robot = _empty()
        await (await _classic(robot)).async_create_event(dtstart=_at(0), summary="Morning")
        ((key, value),) = robot.sent
        assert key == "cleanSchedule2"
        assert isinstance(value, list) and len(value) == 1

    @pytest.mark.asyncio
    async def test_a_robot_that_does_not_report_the_schedule_is_no_error(self, caplog):
        """Sent, but not confirmed: the log says why the calendar lags."""
        caplog.set_level("INFO")
        robot = _empty(answers=False)
        await (await _classic(robot)).async_create_event(dtstart=_at(0), summary="Morning")
        assert len(robot.sent) == 1
        assert "has not reported the schedule the calendar sent" in caplog.text

class TestTheMaintenanceCalendar:
    """4.5.0 (E13, K): read-only, all-day due dates, on its own option."""

    async def _setup(self, options, kind=None, maintenance=True):
        from custom_components.roomba_plus.calendar import async_setup_entry
        from custom_components.roomba_plus.models import ConnectionType

        config_entry = make_entry()
        config_entry.options = options
        config_entry.runtime_data.connection_type = kind or ConnectionType.LOCAL_PUSH
        config_entry.runtime_data.blid = "B"
        config_entry.runtime_data.maintenance = MagicMock() if maintenance else None
        added: list = []
        await async_setup_entry(MagicMock(), config_entry, added.extend)
        return [type(e).__name__ for e in added]

    @pytest.mark.asyncio
    async def test_only_with_its_option(self):
        from custom_components.roomba_plus.models import ConnectionType

        assert await self._setup({}) == ["RoombaScheduleCalendar"]
        assert await self._setup({"maintenance_calendar": True, "enable_schedule_calendar": False}) == [
            "RoombaMaintenanceCalendar",
        ]
        assert await self._setup(
            {"maintenance_calendar": True}, ConnectionType.CLOUD_ONLY,
        ) == ["PrimeScheduleCalendar", "RoombaMaintenanceCalendar"]
        assert await self._setup({"maintenance_calendar": True}, maintenance=False) == [
            "RoombaScheduleCalendar",
        ]

    def _calendar(self, items):
        from types import SimpleNamespace

        from custom_components.roomba_plus.calendar import RoombaMaintenanceCalendar

        entry = make_entry()
        entry.runtime_data.maintenance = SimpleNamespace(items=items)
        cal = RoombaMaintenanceCalendar(None, "B", entry)
        cal.hass = hass_mock()
        cal._wording = {}
        return cal

    def _items(self):
        from homeassistant.util import dt as dt_util

        from custom_components.roomba_plus.maintenance_model import MaintenanceItem

        today = dt_util.now()
        return [
            MaintenanceItem("replace.filter", "replace", "filter",
                            due=(today + datetime.timedelta(days=5)).isoformat(),
                            guide_url="https://g"),
            MaintenanceItem("clean.wheel", "clean", "wheel", interval=14, interval_unit="days",
                            due=(today - datetime.timedelta(days=2)).isoformat()),
            MaintenanceItem("replace.battery", "replace", "battery"),
        ]

    def test_events_are_all_day_and_read_only(self):
        cal = self._calendar(self._items())
        assert cal.unique_id == "roomba_plus_B_maintenance"
        assert cal.suggested_object_id == "maintenance"
        assert not cal.supported_features
        assert cal.new_state_filter({"bbrun": {}}) is False
        events = cal._events()
        assert [e.uid for e in events] == ["clean.wheel", "replace.filter"]
        filt = events[1]
        assert (filt.end - filt.start).days == 1
        assert filt.summary == "Replace the filter"
        assert "[iRobot's guide](https://g)" in filt.description
        assert "wear rate" in filt.description, "a part's date says it is an estimate"
        assert "wear rate" not in events[0].description

    @pytest.mark.asyncio
    async def test_the_next_event_and_a_range(self):
        from homeassistant.util import dt as dt_util

        cal = self._calendar(self._items())
        assert cal.event.uid == "replace.filter"
        now = dt_util.now()
        found = await cal.async_get_events(
            MagicMock(), now - datetime.timedelta(days=3), now + datetime.timedelta(days=1),
        )
        assert [e.uid for e in found] == ["clean.wheel"]
        assert self._calendar([]).event is None

    @pytest.mark.asyncio
    async def test_it_loads_its_wording(self):
        from unittest.mock import AsyncMock, patch

        from custom_components.roomba_plus import calendar as cal_mod

        cal = self._calendar([])
        with patch.object(cal_mod.IRobotEntity, "async_added_to_hass", AsyncMock()), \
             patch.object(type(cal), "_async_load_wording", AsyncMock()) as load:
            await cal.async_added_to_hass()
        load.assert_awaited_once()


class TestSchedulesOnTwoFloors:
    """#321: a schedule names its map, and room 10 is a room of each."""

    def _calendar(self):
        from types import SimpleNamespace

        from custom_components.roomba_plus.calendar import PrimeScheduleCalendar
        from custom_components.roomba_plus.models import RoombaData

        def schedule(sid, map_id):
            return SimpleNamespace(schedule_id=sid, options=SimpleNamespace(
                commands=[{"p2map_id": map_id, "regions": [{"region_id": "10"}]}]))

        data = RoombaData(blid="0123456789ABCDEF")
        data.prime_room_names_by_map = {
            "M1": {"10": "Dining Room", "12": "Kitchen"}, "M2": {"10": "Office", "100": "Rug"}}
        data.prime_room_names = {"10": "Dining Room", "12": "Kitchen", "100": "Rug"}
        data.prime_schedule_coordinator = SimpleNamespace(
            data=[("c", [schedule("s1", "M1"), schedule("s2", "M2")])],
            room_names={"10": "Master Bedroom", "12": "Kitchen"},
            room_names_by_map={"M1": {"10": "Dining Room", "12": "Kitchen"},
                               "M2": {"10": "Master Bedroom"}},
        )
        entry = make_entry(runtime_data=data)
        return PrimeScheduleCalendar("0123456789ABCDEF", entry)

    async def test_an_event_names_the_rooms_of_its_own_map(self):
        calendar = self._calendar()
        calendar._cached_room_names = calendar._fetch_room_names()
        assert calendar._zone_labels(["10", "100"], "s1") == ["Dining Room", "Rug"]
        assert calendar._zone_labels(["10"], "s2") == ["Master Bedroom"]
        assert calendar._zone_labels(["10", "99"], None) == ["Master Bedroom", "Zone 99"]


# ── Events that are made, changed and deleted, from the dialog to what the robot gets

@pytest.fixture
async def prime(hass):
    """The calendar of a Prime robot with the Kitchen on Mondays at nine, and the robot."""
    robot = SchedulingPrime()
    await robot.refresh()
    c = cal.PrimeScheduleCalendar("BLID", robot.entry)
    c.hass = hass
    return c, robot


def _plan(day, hour, *rooms, **options):
    """A Classic entry. `day`: as the robot counts, 0 is Sunday."""
    cmd = {"command": "start"}
    if rooms:
        cmd |= {"ordered": 1, "pmap_id": "map-1", "user_pmapv_id": "v", "regions": [
            {"region_id": r, "type": "rid", "params": {"twoPass": True}} for r in rooms]}
    return {"enabled": True, "type": 0, "start": {"day": day, "hour": hour, "min": 0}, "cmd": cmd, **options}


KITCHEN = _plan([1, 3, 5], 9, "1")          # Monday, Wednesday, Friday
HALL = _plan([1], 15, "2")                  # Monday afternoon
SMART = {"sku": "i755840", "cap": {"pose": 1, "pmaps": 4}, "pmaps": [{"map-1": "260918T160000"}]}
EPHEMERAL = {"sku": "R980040", "cap": {"pose": 1}, "cleanSchedule": {
    "cycle": ["none", "start", "none", "start", "none", "none", "none"],
    "h": [0, 9, 0, 9, 0, 0, 0], "m": [0] * 7}}


@pytest.fixture
def classic(hass, monkeypatch, quick_robot, enable_custom_integrations):  # noqa: F811
    """Sets up a Classic robot with this schedule, and gives its calendar and what was sent."""
    async def _set_up(schedule=None, robot=SMART):
        replay = Replay(hass, monkeypatch)
        fake = SchedulingRobot(replay.blid)
        state = {"name": "R", "batPct": 100, **robot,
                 "cleanMissionStatus": {"cycle": "none", "phase": "charge", "error": 0, "notReady": 0}}
        rooms = None
        if schedule is not None:
            state["cleanSchedule2"] = schedule
            rooms = smart_map("map-1", [("1", "Kitchen", 300), ("2", "Hall", 300)])
        await replay.setup(state, robot=fake, platforms=("calendar",), cloud_pmaps=rooms)
        (entity_id,) = [e for e in hass.states.async_entity_ids("calendar") if "schedule" in e]
        return hass.data["calendar"].get_entity(entity_id), fake.sent
    return _set_up


async def _event(hass, calendar, weekday, hour):
    """The event on a Python weekday, Monday 0."""
    now = dt_util.now().replace(hour=0, minute=0) + dt.timedelta(days=1)
    (found,) = [e for e in await calendar.async_get_events(hass, now, now + dt.timedelta(days=7))
                if (e.start.weekday(), e.start.hour) == (weekday, hour)]
    return found


def _edited(event, **changes):
    """An event as the dialog sends it back: whole, with what we wrote ourselves."""
    return {"dtstart": event.start, "dtend": event.end, "summary": event.summary,
            "description": event.description, **({"rrule": event.rrule} if event.rrule else {}), **changes}


class TestWhatAnEventSays:

    @pytest.mark.parametrize(("rule", "often"), [
        (None, None), ("", None), ("RRULE:FREQ=weekly;BYDAY=MO", "WEEKLY"), ("FREQ=WEEKLY;INTERVAL=1", "WEEKLY"),
        ("FREQ=WEEKLY;INTERVAL=2;BYDAY=TU", "BI_WEEKLY"), ("FREQ=MONTHLY", "MONTHLY"),
    ])
    def test_a_rule_is_one_of_the_robots_frequencies(self, rule, often):
        assert cal._frequency_of(rule) == often

    @pytest.mark.parametrize("rule", [
        "FREQ=DAILY", "FREQ=HOURLY", "INTERVAL=2", "FREQ=WEEKLY;COUNT=3", "FREQ=WEEKLY;INTERVAL=3",
        "FREQ=WEEKLY;UNTIL=20270201"])
    def test_a_rule_that_no_robot_can_store_is_refused(self, rule):
        with pytest.raises(ServiceValidationError, match="cannot express"):
            cal._frequency_of(rule)

    @pytest.mark.parametrize(("start", "text"), [
        ({}, "start time"), ({"dtstart": dt.date(2026, 9, 21)}, "All-day")])
    async def test_no_time_of_day_is_refused(self, prime, start, text):
        c, robot = prime
        with pytest.raises(ServiceValidationError, match=text):
            await c.async_create_event(summary="Kitchen", **start)
        with pytest.raises(ServiceValidationError, match=text):
            await c.async_update_event("S1", start)
        assert robot.home.writes == []


class TestPrimeEvents:
    """An event stands for the whole schedule."""

    async def test_a_new_event_cleans_the_rooms_it_names(self, hass, prime):
        c, robot = prime
        await c.async_create_event(
            dtstart=_at(4, 7), summary="Before work", description="hall, mop", rrule="FREQ=WEEKLY;BYDAY=TU,FR")
        assert robot.planned()[1] == ([2, 5], 7, [("rid", "7", None)])
        (made,) = robot.home.created
        assert (made["name"], made["frequency"]) == ("Before work", "WEEKLY")
        assert made["commands"][0]["command"]["regions"][0]["params"]["operatingMode"] == 4

    async def test_without_a_rule_it_cleans_once_on_its_date(self, prime):
        c, robot = prime
        day = _at(2) + dt.timedelta(days=14)
        await c.async_create_event(dtstart=day, summary="Cleaning: Sofa")
        (made,) = robot.home.created
        assert (made["frequency"], made["after"]["dayOfMonth"]) == ("ONCE", day.day)
        assert robot.planned()[1][2][0][:2] == ("zid", "3")

    async def test_a_room_that_is_none_is_refused(self, prime):
        """A typo must not plan the whole home."""
        c, robot = prime
        with pytest.raises(ServiceValidationError) as refused:
            await c.async_create_event(dtstart=_at(0), summary="Cleaning: Kitchn")
        assert refused.value.translation_key == "calendar_room_not_found" and not robot.home.writes

    async def test_another_time_changes_nothing_else(self, hass, prime):
        c, robot = prime
        event = await _event(hass, c, 0, 9)
        assert (event.uid, event.summary) == ("S1", "Cleaning (vacuum): Kitchen")
        before = robot.home.options("S1")
        await c.async_update_event("S1", _edited(event, dtstart=event.start.replace(hour=11)))
        assert robot.home.options("S1") == {**before, "start": {"day": [1], "hour": 11, "min": 0}}

    async def test_a_description_changes_the_rooms_and_keeps_the_name(self, hass, prime):
        """The title we wrote is not a name the user gave."""
        c, robot = prime
        await c.async_update_event("S1", _edited(await _event(hass, c, 0, 9), description="hall"))
        assert robot.home.options("S1")["name"] == "Mine"
        assert ("rid", "7") in [one[:2] for one in robot.planned()[0][2]]

    async def test_it_moves_with_its_date_or_with_its_rule(self, hass, prime):
        """An entry could not be moved to another day."""
        c, robot = prime
        event = await _event(hass, c, 0, 9)
        await c.async_update_event("S1", _edited(
            event, dtstart=event.start + dt.timedelta(days=2), rrule="FREQ=WEEKLY"))
        assert robot.planned()[0][0] == [3]
        await c.async_update_event("S1", _edited(event, rrule="FREQ=WEEKLY;BYDAY=FR,SA"))
        assert robot.planned()[0][0] == [5, 6]
        # Several days say nothing about which one was moved.
        await c.async_update_event("S1", _edited(event, rrule="FREQ=WEEKLY"))
        assert robot.planned()[0][0] == [5, 6]

    @pytest.mark.parametrize(("title", "rooms", "name"), [
        ("Cleaning: Hall, Sofa", [("rid", "7"), ("zid", "3")], "Cleaning: Hall, Sofa"),
        ("Before lunch", [("rid", "12")], "Before lunch"),
        ("", [("rid", "12")], "Mine"),
    ])
    async def test_a_new_title_can_change_the_rooms(self, hass, prime, title, rooms, name):
        c, robot = prime
        event = await _event(hass, c, 0, 9)
        await c.async_update_event("S1", _edited(event, summary=title))
        assert [one[:2] for one in robot.planned()[0][2]] == rooms
        assert robot.home.options("S1")["name"] == name

    async def test_a_one_time_cleaning_has_no_rule_and_moves_with_its_date(self, hass):
        """With a weekly rule, a client that sends it back made it weekly."""
        day = _at(0)
        robot = SchedulingPrime(prime_schedule("S1", 1, 9, "12", frequency="ONCE", after={
            "year": day.year, "month": day.month, "dayOfMonth": day.day}))
        await robot.refresh()
        c = cal.PrimeScheduleCalendar("BLID", robot.entry)
        c.hass = hass
        (event,) = await c.async_get_events(hass, day - dt.timedelta(days=1), day + dt.timedelta(days=30))
        assert event.rrule is None
        later = event.start + dt.timedelta(days=15)
        await c.async_update_event("S1", _edited(event, dtstart=later))
        kept = robot.home.options("S1")
        assert (kept["frequency"], kept["start"]["day"]) == ("ONCE", [2])
        assert (kept["after"]["month"], kept["after"]["dayOfMonth"]) == (later.month, later.day)

    async def test_one_occurrence_cannot_be_changed(self, prime):
        """Applied to all of them it would change days nobody chose."""
        c, robot = prime
        with pytest.raises(ServiceValidationError, match="single occurrence"):
            await c.async_update_event("S1", {"dtstart": _at(0)}, recurrence_range="THISEVENT")
        assert robot.home.writes == []

    async def test_an_event_is_deleted(self, prime):
        c, robot = prime
        await c.async_delete_event("S1")
        assert robot.planned() == []


class TestClassicEvents:
    """An event stands for one day of a schedule."""

    async def test_moving_one_keeps_its_rooms_and_the_others(self, hass, classic):
        calendar, sent = await classic([KITCHEN, HALL])
        event = await _event(hass, calendar, 0, 9)
        assert event.summary == "Cleaning: Kitchen"
        await calendar.async_update_event(event.uid, _edited(event, dtstart=event.start.replace(hour=10)))
        assert [value for _key, value in sent] == [[
            {**KITCHEN, "start": {"day": [3, 5], "hour": 9, "min": 0}},
            {**KITCHEN, "start": {"day": [1], "hour": 10, "min": 0}},
            HALL,
        ]]

    async def test_repeat_on_another_day_wins_over_the_start_date(self, hass, classic):
        calendar, sent = await classic([HALL])
        event = await _event(hass, calendar, 0, 15)
        await calendar.async_update_event(event.uid, _edited(event, rrule="FREQ=WEEKLY;BYDAY=TU,TH"))
        assert [value for _key, value in sent] == [[{**HALL, "start": {"day": [2, 4], "hour": 15, "min": 0}}]]

    @pytest.mark.parametrize(("title", "regions"), [
        ("Cleaning: Hall", ["2"]), ("Cleaning", []), ("Before lunch", ["1"])])
    async def test_a_new_title_can_change_the_rooms(self, hass, classic, title, regions):
        calendar, sent = await classic([_plan([1], 9, "1")])
        event = await _event(hass, calendar, 0, 9)
        await calendar.async_update_event(event.uid, _edited(
            event, summary=title, dtstart=event.start.replace(hour=10)))
        ((stored,),) = [sent[-1][1]]
        assert stored["start"]["hour"] == 10
        assert [r["region_id"] for r in stored["cmd"].get("regions", [])] == regions

    async def test_too_close_to_another_clean_is_refused(self, hass, classic):
        calendar, sent = await classic([KITCHEN, HALL])
        event = await _event(hass, calendar, 0, 9)
        with pytest.raises(ServiceValidationError) as refused:
            await calendar.async_update_event(event.uid, _edited(event, dtstart=event.start.replace(hour=14)))
        assert refused.value.translation_key == "schedule_too_close" and not sent

    @pytest.mark.parametrize(("rrule", "stored"), [(None, 1), ("FREQ=WEEKLY;BYDAY=MO", 0)])
    async def test_a_one_time_cleaning_is_one_event_without_a_rule(self, hass, classic, rrule, stored):
        """An edit keeps it a one-time one unless a rule is set."""
        calendar, sent = await classic([_plan([1], 9, "1", type=1)])
        now = dt_util.now()
        (event,) = await calendar.async_get_events(
            hass, now - dt.timedelta(days=30), now + dt.timedelta(days=30))
        assert event.rrule is None
        assert calendar.event.rrule is None
        await calendar.async_update_event(
            event.uid, _edited(event, dtstart=event.start.replace(hour=10), rrule=rrule))
        assert [(e["type"], e["start"]["hour"]) for e in sent[0][1]] == [(stored, 10)]

    async def test_deleting_one_of_two_on_a_day_keeps_the_other(self, hass, classic):
        calendar, sent = await classic([KITCHEN, HALL])
        await calendar.async_delete_event((await _event(hass, calendar, 0, 9)).uid)
        assert [value for _key, value in sent] == [
            [{**KITCHEN, "start": {"day": [3, 5], "hour": 9, "min": 0}}, HALL]]

    async def test_an_event_that_is_gone_is_refused(self, classic):
        calendar, sent = await classic([KITCHEN])
        for uid in ("weekday-1-0800-1", "weekday-7-0900-1", "hh_abc_s_AE3C"):
            for change in (calendar.async_delete_event(uid),
                           calendar.async_update_event(uid, {"dtstart": dt_util.now()})):
                with pytest.raises(ServiceValidationError) as refused:
                    await change
                assert refused.value.translation_key == "schedule_entry_unknown"
        assert not sent

    @pytest.mark.parametrize(("title", "regions"), [("Cleaning: Kitchen", ["1"]), ("Morning", [])])
    async def test_a_new_event_cleans_the_rooms_it_names(self, hass, classic, title, regions):
        calendar, sent = await classic([HALL])
        monday = (await _event(hass, calendar, 0, 15)).start
        await calendar.async_create_event(
            dtstart=monday.replace(hour=9), dtend=monday, summary=title, rrule="FREQ=WEEKLY;BYDAY=MO,WE")
        kept, new = sent[0][1]
        assert kept == HALL and new["start"] == {"day": [1, 3], "hour": 9, "min": 0}
        assert [r["region_id"] for r in new["cmd"].get("regions", [])] == regions

    async def test_without_a_rule_it_cleans_once_in_the_coming_week(self, classic, monkeypatch):
        """The robot keeps a weekday and no date: a later one is for Home Assistant."""
        calendar, sent = await classic([])
        # The library asks the real clock whether the day is over.
        monkeypatch.undo()
        day = dt_util.now().replace(hour=9, minute=0) + dt.timedelta(days=3)
        await calendar.async_create_event(dtstart=day + dt.timedelta(days=7), summary="Kitchen")
        assert not sent
        await calendar.async_create_event(dtstart=day, summary="Kitchen")
        ((new,),) = [sent[0][1]]
        assert (new["type"], new["start"]["day"]) == (1, [(day.weekday() + 1) % 7])

    async def test_a_rule_that_is_not_weekly_is_refused(self, hass, classic):
        calendar, sent = await classic([KITCHEN])
        event = await _event(hass, calendar, 0, 9)
        for rule in ("FREQ=MONTHLY", "FREQ=WEEKLY;INTERVAL=2"):
            with pytest.raises(ServiceValidationError) as refused:
                await calendar.async_create_event(dtstart=event.start, summary="x", rrule=rule)
            assert refused.value.translation_key == "schedule_only_weekly"
            with pytest.raises(ServiceValidationError):
                await calendar.async_update_event(event.uid, _edited(event, rrule=rule))
        assert not sent

    async def test_a_change_and_an_action_at_once_both_stay(self, hass, classic):
        calendar, sent = await classic([KITCHEN, HALL])
        event = await _event(hass, calendar, 0, 15)
        await asyncio.gather(
            calendar.async_delete_event(event.uid),
            schedule_actions.async_create(
                hass, calendar._config_entry, {"days": ["sat"], "time": dt.time(9, 0)}))
        assert [one["start"]["day"] for one in sent[-1][1]] == [[1, 3, 5], [6]]


class TestEventsOfARobotWithoutRooms:
    """`cleanSchedule` of a 900 series: one cleaning a day, Monday and Wednesday at nine."""

    async def test_one_moves(self, hass, classic):
        calendar, sent = await classic(robot=EPHEMERAL)
        event = await _event(hass, calendar, 0, 9)
        await calendar.async_update_event(event.uid, _edited(event, rrule="FREQ=WEEKLY;BYDAY=FR"))
        assert [d for d, on in enumerate(sent[0][1]["cycle"]) if on == "start"] == [3, 5]
        assert sent[0][1]["h"][5] == 9

    async def test_a_day_that_is_taken_is_not_overwritten(self, hass, classic):
        calendar, sent = await classic(robot=EPHEMERAL)
        event = await _event(hass, calendar, 0, 9)
        wednesday = (await _event(hass, calendar, 2, 9)).start.replace(hour=11)
        with pytest.raises(ServiceValidationError) as refused:
            await calendar.async_update_event(event.uid, _edited(event, rrule="FREQ=WEEKLY;BYDAY=WE"))
        assert refused.value.translation_key == "schedule_day_taken"
        with pytest.raises(ServiceValidationError):
            await calendar.async_create_event(
                dtstart=wednesday, summary="Morning", rrule="FREQ=WEEKLY;BYDAY=WE")
        assert not sent

    async def test_one_is_deleted(self, hass, classic):
        calendar, sent = await classic(robot=EPHEMERAL)
        await calendar.async_delete_event((await _event(hass, calendar, 0, 9)).uid)
        assert [d for d, on in enumerate(sent[0][1]["cycle"]) if on == "start"] == [3]

    async def test_it_names_no_rooms(self, hass, classic):
        """It knows neither rooms nor zones."""
        calendar, sent = await classic(robot=EPHEMERAL)
        friday = (await _event(hass, calendar, 0, 9)).start + dt.timedelta(days=4)
        with pytest.raises(ServiceValidationError) as refused:
            await calendar.async_create_event(dtstart=friday, summary="Cleaning: Kitchen")
        assert refused.value.translation_key == "calendar_room_not_found" and not sent
        await calendar.async_create_event(dtstart=friday, summary="Kitchen", rrule="FREQ=WEEKLY;BYDAY=FR")
        assert [d for d, on in enumerate(sent[0][1]["cycle"]) if on == "start"] == [1, 3, 5]


@given(st.integers(0, 6), st.integers(0, 23), st.integers(0, 59),
       st.lists(st.from_regex(r"[0-9]{1,3}", fullmatch=True)))
def test_an_events_identity_finds_its_schedule(day, hour, minute, rooms):
    def _stored(at):
        return Schedule(weekdays=[day], start=dt.time(at, minute), enabled=True,
                        stored=_plan([(day + 1) % 7], at, *rooms))

    uid = schedule_actions.event_uid(day, dt.time(hour, minute), rooms)
    assert schedule_actions._day_of([_stored((hour + 1) % 24), _stored(hour)], uid) == (1, day)


async def test_an_event_of_today_counts_in_home_assistants_time_zone(prime):
    """The computer may run in UTC, where this hour is over."""
    c, robot = prime
    before = dt_util.get_default_time_zone()
    dt_util.set_default_time_zone(dt.timezone(dt.timedelta(hours=-12)))
    try:
        await c.async_create_event(dtstart=dt_util.now() + dt.timedelta(minutes=2), summary="Hall")
    finally:
        dt_util.set_default_time_zone(before)
    assert robot.home.created[0]["frequency"] == "ONCE"
