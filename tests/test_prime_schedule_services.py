"""The three actions that write schedules. A write replaces the whole
container, so a list from an old or partial read deletes schedules. Tested most: the
lock, whether a schedule is the only one in its container, and that nothing is written
after a read that failed."""

from tests.config_entries import make_entry
from tests.conftest import hass_mock
from tests.entities import built
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.exceptions import ServiceValidationError
from roombapy_prime import CloudError
from roombapy_prime.models.schedules_dnd import ScheduleOptions, ScheduleTime
from custom_components.roomba_plus import prime_schedule_services as pss
import datetime as dt
import copy
from dataclasses import replace
import json
import pathlib
from tests.clients import prime_client
from tests.prime_household import PrimeHousehold
from tests.runtime_data import runtime_data


def _options(schedule_id="S1", *, name="Regular Schedule", enabled=True,
             regions=("11", "13")):
    from roombapy_prime.models.schedules_dnd import HouseholdSchedule

    return HouseholdSchedule.from_json({
        "schedule_id": schedule_id,
        "options": {
            "name": name, "enabled": enabled, "frequency": "WEEKLY",
            "robot_id": "BLID",
            "start": {"day": [1], "hour": 9, "min": 0},
            "commands": [{"command": {
                "command": "start", "robot_id": "BLID", "p2map_id": "map1", "ordered": 1,
                "select_all": False, "params": {"routine_modified": True},
                "regions": [
                    {"type": "rid", "region_id": r, "params": {
                        "operatingMode": 2, "suctionLevel": 3,
                        "twoPass": False, "padWetness": {"padPlate": 1},
                    }}
                    for r in regions
                ],
            }}],
        },
    })


def _home(groups, *, household_id="h1", **given):
    """An entry on a household with these groups. `home.robot` takes what the household does
    not answer, such as a new schedule."""
    home = PrimeHousehold(groups)
    home.robot = prime_client()
    home.robot.create_schedules = AsyncMock()
    for name in ("get_schedules", "edit_schedule", "remove_schedule"):
        setattr(home.robot, name, getattr(home.rest, name))
    entry = make_entry()
    entry.entry_id = "e1"
    entry.runtime_data = runtime_data(
        prime_robot=home.robot, prime_rest=home.robot, prime_household_id=household_id,
        **{"prime_room_names": {"11": "Kitchen", "13": "Hall"}, "prime_schedule_coordinator": None,
           **given})
    return entry, home


async def _call(handler, entry, module, data, schedule_id="S1"):
    registry_entry = SimpleNamespace(
        entity_id="switch.x", unique_id=f"BLID_schedule_{schedule_id}")
    with patch.object(module, "_prime_entry_for", return_value=(entry, registry_entry)):
        return await handler(MagicMock(), SimpleNamespace(data=data))


def _of_this_robot(groups):
    return _home(groups, blid="BLID")


class TestDeleteChoosesTheRightPath:
    """A container holding one schedule is deleted outright; a shared one
    is rewritten without it. Getting that backwards deletes somebody
    else's schedule.
    """

    @pytest.mark.asyncio
    async def test_a_sole_occupant_deletes_the_container(self):
        entry, home = _of_this_robot([("C1", [_options("S1")])])

        await _call(pss._async_delete, entry, pss, {"entity_id": "switch.x"})

        assert home.writes == [("DELETE", "C1")]
        assert home.groups == {}

    @pytest.mark.asyncio
    async def test_a_shared_container_is_rewritten_without_it(self):
        """Never seen in the field -- every container observed holds one
        schedule. Built so the first multi-schedule container is not also
        the first bug."""
        entry, home = _of_this_robot([("C1", [_options("S1"), _options("S2")])])

        await _call(pss._async_delete, entry, pss, {"entity_id": "switch.x"})

        assert home.writes == [("PUT", "C1")]
        assert home.enabled == {"S2": True}

    @pytest.mark.asyncio
    async def test_a_schedule_added_meanwhile_keeps_the_container(self):
        """Whether the whole container goes is decided by the reading right before the write."""
        entry, home = _of_this_robot([("C1", [_options("S1")])])
        home.meanwhile = lambda read: read == 2 and home.keeps(
            [("C1", [_options("S1"), _options("NEW")])])

        await _call(pss._async_delete, entry, pss, {"entity_id": "switch.x"})

        assert home.enabled == {"NEW": True}

    @pytest.mark.asyncio
    async def test_a_schedule_that_vanished_is_not_written_around(self):
        entry, home = _of_this_robot([("C1", [_options("OTHER")])])

        with pytest.raises(ServiceValidationError):
            await _call(pss._async_delete, entry, pss, {"entity_id": "switch.x"})
        assert home.writes == []


class TestNothingIsWrittenFromAFailedRead:
    """A write replaces the whole container. A list built
    from a read that failed is not a smaller list -- it is a deletion.
    """

    @pytest.mark.parametrize("failing", [1, 2], ids=["ours", "the one before the write"])
    @pytest.mark.parametrize(("handler", "data"), [
        ("_async_delete", {}), ("_async_update", {"enabled": False}),
    ])
    @pytest.mark.asyncio
    async def test_it_refuses(self, handler, data, failing):
        entry, home = _of_this_robot([("C1", [_options("S1")])])

        def offline(read):
            home.reading_fails = read == failing

        home.meanwhile = offline

        with pytest.raises((ServiceValidationError, CloudError)):
            await _call(getattr(pss, handler), entry, pss, {"entity_id": "switch.x", **data})
        assert home.writes == []


class TestTheEntityMustBeAScheduleSwitch:
    """The schedule id comes out of the switch's unique_id. Pointed at a
    vacuum or a sensor, the service has to say so rather than build a
    request around a meaningless id."""

    def test_a_foreign_unique_id_is_refused(self):
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus.prime_schedule_services import (
            _schedule_id_from,
        )

        entry = SimpleNamespace(entity_id="switch.other", unique_id="BLID_child_lock")

        with pytest.raises(ServiceValidationError):
            _schedule_id_from(entry, "BLID")

    def test_a_schedule_switch_yields_its_id(self):
        from custom_components.roomba_plus.prime_schedule_services import (
            _schedule_id_from,
        )

        entry = SimpleNamespace(entity_id="switch.s", unique_id="BLID_schedule_hh_x_s")

        assert _schedule_id_from(entry, "BLID") == "hh_x_s"

    def test_another_robots_switch_is_refused(self):
        """The prefix carries the blid, so a second robot in the same
        entry cannot have its schedules edited through the first."""
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus.prime_schedule_services import (
            _schedule_id_from,
        )

        entry = SimpleNamespace(entity_id="switch.s", unique_id="OTHER_schedule_x")

        with pytest.raises(ServiceValidationError):
            _schedule_id_from(entry, "BLID")


class TestRegionsAreReadThroughEitherShape:
    """`ScheduleOptions.from_json` unwraps the command envelope, so a
    parsed schedule holds the inner dict while the wire carries the
    wrapper. Reading only one of them is a mistake this project has
    already made once, in the switch labels."""

    def _regions(self, command):
        from custom_components.roomba_plus.prime_schedule_services import _regions_of

        return _regions_of(command)

    def test_the_wire_shape(self):
        wrapped = {"command": {"regions": [{"region_id": "11"}]}}
        assert self._regions(wrapped) == [{"region_id": "11"}]

    def test_the_parsed_shape(self):
        assert self._regions({"regions": [{"region_id": "13"}]}) == [
            {"region_id": "13"}
        ]

    def test_nonsense_yields_nothing_rather_than_raising(self):
        for value in (None, "x", 7, {}, {"command": "x"}, {"regions": "x"}):
            assert self._regions(value) == []


class TestFourSilentSignatureBugs:
    """Helpers below build a real update call, so these test what the
    code DOES rather than how it is spelled."""

    """All four found by @utkjmitch from overnight debug logs, and all
    four the same species: a call signature or an attribute changed in
    one layer and not the other, invisible because the failure output
    matches the boring case.

    No history. No save button. No progress. Each read as "nothing to
    report" and each failed on EVERY call, not occasionally.
    """

    def test_the_history_sync_passes_the_blid(self):
        """`get_mission_history()` needs the blid. Without it the call fails and shows
        as "imported 0 missions", which reads like a robot without a history."""

        from custom_components.roomba_plus import prime_mission_sync

        # The call is made and its argument looked at.
        import asyncio
        from unittest.mock import MagicMock

        from custom_components.roomba_plus import prime_mission_sync

        robot = prime_client()
        robot.blid = "BLID"
        robot.get_mission_history.return_value = []

        asyncio.run(prime_mission_sync._async_sync_locked(
            MagicMock(), robot, MagicMock()
        ))

        robot.get_mission_history.assert_awaited_once_with("BLID")

    def test_the_status_coordinator_owns_the_trail_id(self):
        """`_note_phase_for_timer` is on PrimeStatusCoordinator, so
        `_trail_mission_id` is set there. Without it the first line of every phase
        update raises, and trail, dock position and mission timer stand still."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.prime_coordinator import (
            PrimeStatusCoordinator,
        )

        coordinator = built(PrimeStatusCoordinator)
        PrimeStatusCoordinator.__init__(
            coordinator, MagicMock(), MagicMock(), "BLID", MagicMock()
        )

        assert coordinator._trail_mission_id is None

    @pytest.mark.asyncio
    async def test_an_edit_without_rooms_does_not_ask_to_resolve_none(self, hass):
        """The key's presence is what triggers the room rewrite, so
        setting it to None asked the resolver to iterate nothing."""
        entry, home = _home([("C1", [_options("S1")])], blid="BLID")
        with patch.object(pss, "_refresh", AsyncMock()), patch.object(pss, "_resolve_rooms") as resolve:
            await pss.async_update_schedule_from_calendar(
                hass, entry, "S1", name="x", weekday=1, hour=10, minute=0,
                frequency="WEEKLY", room_ids=[], note="")

        resolve.assert_not_called()
        assert home.options("S1")["start"] == {"day": [1], "hour": 10, "min": 0}


class TestAnEditKeepsTheWholeSeriesDays:
    """An edit of one occurrence keeps the series: Home Assistant hands over the one
    that was clicked, and an edit that names no days changes none."""

    def _days(self, existing, weekday=0, explicit=None):
        from custom_components.roomba_plus.prime_schedule_services import (
            _days_for_update,
        )

        return _days_for_update(existing, weekday, explicit)

    def test_the_series_keeps_all_its_days(self):
        """His case: Mon/Tue/Wed edited from the Monday occurrence.

        **THE ROBOT COUNTS FROM SUNDAY**, so Mon/Tue/Wed is `[1, 2, 3]`.
        These tests were written with `[0, 1, 2]` and passed, because
        the table under test carried the same off-by-one — which is how
        his schedule came back as Tue/Wed/Thu with every test green."""
        assert self._days([1, 2, 3], weekday=1) == ["mon", "tue", "wed"]

    def test_editing_a_wednesday_does_not_move_the_series(self):
        assert self._days([1, 2, 3], weekday=3) == ["mon", "tue", "wed"]

    def test_an_explicit_rule_wins(self):
        """A user who actually changed the recurrence gets what they
        asked for."""
        assert self._days([1, 2, 3], weekday=1, explicit=[5, 6]) == ["fri", "sat"]

    def test_a_schedule_with_no_days_falls_back_to_the_occurrence(self):
        """What a brand-new entry looks like."""
        assert self._days(None, weekday=4) == ["thu"]
        assert self._days([], weekday=4) == ["thu"]

    def test_an_unusable_day_does_not_lose_the_edit(self):
        """Losing one day of a series is recoverable; losing the edit is
        not."""
        assert self._days([1, 99, 3], weekday=1) == ["mon", "wed"]
        assert self._days([99], weekday=6) == ["sat"]


class TestOneWeekdayNumberingOnly:
    """One table of weekdays, counted from Sunday as the robot does. With a second one
    from Monday an edit moves every day by one."""

    def test_the_two_tables_are_one(self):
        """Derived rather than written twice, so they cannot drift
        apart again."""
        from custom_components.roomba_plus.prime_schedule_services import (
            _WEEKDAYS,
            _WEEKDAY_TO_WIRE,
        )

        assert _WEEKDAY_TO_WIRE == {v: k for k, v in _WEEKDAYS.items()}

    def test_sunday_is_zero(self):
        """The robot's numbering, not Python's."""
        from custom_components.roomba_plus.prime_schedule_services import (
            _WEEKDAY_TO_WIRE,
        )

        assert _WEEKDAY_TO_WIRE[0] == "sun"
        assert _WEEKDAY_TO_WIRE[1] == "mon"

    def test_his_series_round_trips(self):
        """Mon/Tue/Wed in, Mon/Tue/Wed out."""
        from custom_components.roomba_plus.prime_schedule_services import (
            _WEEKDAYS,
            _days_for_update,
        )

        stored = [_WEEKDAYS[d] for d in ("mon", "tue", "wed")]

        assert _days_for_update(stored, _WEEKDAYS["mon"], None) == [
            "mon", "tue", "wed"
        ]


class TestASingleDayScheduleMovesWithTheEdit:
    """A schedule with one day moves with the edit. Home Assistant sends no BYDAY when
    an entry is moved, and with one day there is no series to protect."""

    @staticmethod
    def _days(existing, weekday, explicit=None):
        from custom_components.roomba_plus.prime_schedule_services import (
            _days_for_update,
        )

        return _days_for_update(existing, weekday, explicit)

    def test_one_stored_day_follows_the_edit(self):
        #  takes a Sunday-based wire index, matching
        # what the calendar passes after its own conversion.
        # Stored Monday (1), edited to Wednesday (3).
        assert self._days([1], 3) == ["wed"]

    def test_a_series_is_still_preserved(self):
        """Mon/Wed/Fri stays Mon/Wed/Fri when one occurrence moves."""
        assert set(self._days([1, 3, 5], 3)) == {"mon", "wed", "fri"}

    def test_an_explicit_recurrence_still_wins(self):
        assert self._days([1, 3, 5], 3, explicit=[0]) == ["sun"]

    def test_no_stored_days_falls_back_to_the_edit(self):
        assert self._days([], 3) == ["wed"]


class TestReshapedOptions:
    """`_reshaped_options` lays the requested changes over a template, for a new
    schedule and for a change. A missing field means "leave alone", not "clear"."""

    def _template(self, **kw):
        from roombapy_prime.models.schedules_dnd import (
            ScheduleFrequency,
            ScheduleOptions,
            ScheduleTime,
        )

        basis = {
            "name": "Morning",
            "enabled": True,
            "frequency": ScheduleFrequency.WEEKLY,
            # `day` is a LIST of weekday numbers, not one day.
            "start": ScheduleTime(day=[1], hour=9, min=30),
        }
        basis.update(kw)
        return ScheduleOptions(**basis)

    def _reshape(self, call_data, template=None):
        from custom_components.roomba_plus.prime_schedule_services import (
            _reshaped_options,
        )

        return _reshaped_options(
            template or self._template(), call_data, [], MagicMock()
        )

    def test_an_absent_key_leaves_the_field_alone(self):
        """The whole contract in one assertion."""
        result = self._reshape({"name": "Evening"})

        assert result.name == "Evening"
        assert result.enabled is True
        assert result.start.hour == 9

    def test_the_name_is_replaced_when_given(self):
        assert self._reshape({"name": "Evening"}).name == "Evening"

    def test_disabling_is_not_the_same_as_omitting(self):
        """`enabled: False` must land — a falsy value is still a value."""
        assert self._reshape({"enabled": False}).enabled is False

    def test_a_time_change_keeps_the_day(self):
        """`time` arrives as a datetime.time from the service schema,
        not as a string — voluptuous has already parsed it."""
        import datetime

        result = self._reshape({"time": datetime.time(7, 15)})

        assert result.start.hour == 7
        assert result.start.min == 15
        assert result.start.day == [1]

    def test_a_day_change_keeps_the_time(self):
        result = self._reshape({"days": ["tue"]})

        assert result.start.hour == 9
        assert result.start.min == 30


class TestDaysForUpdate:
    """`_days_for_update` has three rules: an explicit recurrence wins, a schedule of
    several days keeps them, and one of a single day moves with the edit."""

    def _days(self, existing, weekday, explicit=None):
        from custom_components.roomba_plus.prime_schedule_services import (
            _days_for_update,
        )

        return _days_for_update(existing, weekday, explicit)

    def test_an_explicit_recurrence_wins(self):
        """`explicit` carries weekday NUMBERS — _WEEKDAY_TO_WIRE maps
        numbers to wire names, not the other way round."""
        assert self._days([1, 3, 5], 2, [6]) == self._days([], 5, [6])

    def test_a_multi_day_schedule_keeps_its_days(self):
        """Moving Wednesday's clean must not cancel Monday's."""
        result = self._days([1, 3, 5], 2)
        assert len(result) == 3

    def test_a_single_day_schedule_moves_with_the_edit(self):
        """@chairstacker's case. The rule above, applied here, is what
        made a weekday change impossible."""
        result = self._days([1], 4)
        assert len(result) == 1
        assert result != self._days([1], 1)

    def test_a_schedule_with_no_days_takes_the_edited_weekday(self):
        """What a brand-new entry looks like."""
        assert len(self._days([], 3)) == 1


class TestResolveRooms:
    """`_resolve_rooms` turns what a user typed into regions. The names are those of
    the coordinator's `room_names`, as on the switches, and ids pass for rooms without
    one. An unknown name raises: leaving it out would schedule the others only, and
    the user would not know."""

    def _entry(self, room_names=None):
        entry = make_entry()
        coordinator = MagicMock()
        coordinator.room_names = room_names or {}
        entry.runtime_data.prime_schedule_coordinator = coordinator
        return entry

    def _resolve(self, rooms, *, room_names=None, containers=None):
        from custom_components.roomba_plus.prime_schedule_services import (
            _resolve_rooms,
        )

        return _resolve_rooms(
            self._entry(room_names), rooms, containers or []
        )[0]

    def test_a_known_name_resolves_to_its_region(self):
        result = self._resolve(["Kitchen"], room_names={"3": "Kitchen"})
        assert result and str(result[0].get("region_id")) == "3"

    def test_the_match_ignores_case_and_padding(self):
        """The label a user reads may not be what they type."""
        result = self._resolve(["  kitchen "], room_names={"3": "Kitchen"})
        assert result and str(result[0].get("region_id")) == "3"

    def test_a_raw_region_id_passes_through(self):
        """Rooms the map has never named are addressable by number."""
        result = self._resolve(["7"], room_names={})
        assert result and str(result[0].get("region_id")) == "7"

    def test_an_unknown_name_raises_rather_than_being_dropped(self):
        from homeassistant.exceptions import ServiceValidationError

        with pytest.raises(ServiceValidationError):
            self._resolve(["Conservatory"], room_names={"3": "Kitchen"})


# ── Creating and deleting ── A new schedule is made from an existing one, as the API
# needs full options; with none there is a clear message. Deleting the last one of a
# container deletes the container.

def _entry(groups):
    return _home(groups)


@pytest.fixture(autouse=False)
def _io(monkeypatch):
    monkeypatch.setattr(pss, "_refresh", AsyncMock())


def _call_m(**data):
    return SimpleNamespace(data={"entity_id": "switch.robbie_schedule", **data})


def _wire(monkeypatch, readings, *, unreadable=None):
    """An action on S1. `readings`: what the cloud has at each reading, the last one stays;
    `unreadable`: the reading that fails."""
    entry, home = _home(readings[0], blid="BLID")
    monkeypatch.setattr(pss, "_prime_entry_for", lambda _h, _e: (entry, SimpleNamespace()))
    monkeypatch.setattr(pss, "_schedule_id_from", lambda _e, _b: "S1")

    def other_app(read):
        home.reading_fails = read == unreadable
        if 1 < read <= len(readings):
            home.keeps(readings[read - 1])

    home.meanwhile = other_app
    return entry, home


@pytest.mark.usefixtures('_io')
class TestCreateFromCalendar:

    @pytest.mark.asyncio
    async def test_a_new_schedule_is_derived_from_an_existing_one(self, hass, monkeypatch):
        entry, home = _entry([("c1", [_options("S1")])])
        await pss.async_create_schedule_from_calendar(
            hass, entry, name="Morning", weekday=1, hour=7, minute=30,
            frequency="WEEKLY", room_ids=["11"], note=None)
        household, options = home.robot.create_schedules.await_args.args
        assert household == "h1" and len(options) == 1
        assert options[0].name == "Morning"

    @pytest.mark.asyncio
    async def test_without_a_name_it_gets_one_from_its_time(self, hass, monkeypatch):
        entry, home = _entry([("c1", [_options("S1")])])
        await pss.async_create_schedule_from_calendar(
            hass, entry, name=None, weekday=1, hour=7, minute=5, frequency="WEEKLY", room_ids=None, note=None)
        assert home.robot.create_schedules.await_args.args[1][0].name == "HA 07:05"

    @pytest.mark.asyncio
    async def test_no_schedule_to_derive_from_is_a_clear_error(self, hass, monkeypatch):
        entry, home = _entry([])
        with pytest.raises(ServiceValidationError, match="no existing schedule"):
            await pss.async_create_schedule_from_calendar(
                hass, entry, name="x", weekday=1, hour=7, minute=0, frequency="WEEKLY", room_ids=None, note=None)
        home.robot.create_schedules.assert_not_awaited()


@pytest.mark.usefixtures('_io')
class TestDeleteById:

    @pytest.mark.asyncio
    async def test_the_last_schedule_of_a_container_deletes_the_container(self, hass, monkeypatch):
        entry, home = _entry([("c1", [_options("S1")])])
        await pss.async_delete_schedule_by_id(hass, entry, "S1")
        assert home.writes == [("DELETE", "c1")]

    @pytest.mark.asyncio
    async def test_other_schedules_in_the_container_are_kept(self, hass, monkeypatch):
        entry, home = _entry([("c1", [_options("S1"), _options("S2")])])
        await pss.async_delete_schedule_by_id(hass, entry, "S1")
        assert home.writes == [("PUT", "c1")] and home.enabled == {"S2": True}

    @pytest.mark.asyncio
    async def test_a_schedule_already_gone_is_a_clear_error(self, hass, monkeypatch):
        entry, home = _entry([("c1", [_options("S1")])])
        with pytest.raises(ServiceValidationError, match="no longer exists"):
            await pss.async_delete_schedule_by_id(hass, entry, "S9")
        assert home.writes == []


@pytest.mark.usefixtures('_io')
class TestPrimeEntryFor:

    def _hass(self, reg_entry, config_entry):

        hass = hass_mock()
        hass.config_entries.async_get_entry.return_value = config_entry
        return hass, reg_entry

    @pytest.mark.parametrize("case", ["unknown", "foreign", "classic"])
    def test_only_a_prime_robot_is_accepted(self, monkeypatch, case):
        from homeassistant.helpers import entity_registry as er

        reg_entry = None if case == "unknown" else SimpleNamespace(config_entry_id="e1")
        cfg = make_entry(domain="hue" if case == "foreign" else pss.DOMAIN,
                              runtime_data=runtime_data(prime_robot=None, prime_rest=None, prime_household_id=None))
        monkeypatch.setattr(er, "async_get", lambda _h: MagicMock(async_get=lambda _e: reg_entry))
        hass = hass_mock()
        hass.config_entries.async_get_entry.return_value = cfg
        with pytest.raises(ServiceValidationError):
            pss._prime_entry_for(hass, "vacuum.robbie")


@pytest.mark.usefixtures('_io')
class TestCreateService:

    @pytest.mark.asyncio
    async def test_it_answers_with_the_schedule_as_stored(self, hass, monkeypatch):
        """Card I29: the answer is the schedule read back, which here
        differs from the one sent -- the card shows what was stored."""
        before = [("c1", [_options("S1")])]
        entry, home = _wire(monkeypatch, [before, [*before, ("c9", [_options("S9", name="Stored")])]])
        home.robot.create_schedules = AsyncMock(return_value={"household_schedule_id": "c9"})
        result = await pss._async_create(hass, _call_m(days=["mon"], time=dt.time(8, 15)))
        assert home.robot.create_schedules.await_args.args[1][0].name == "HA 08:15"
        assert result["id"] == "S9"
        assert result["name"] == "Stored"
        assert result["time"] == "09:00"
        assert result["confirmed"] is True
        assert result["household_schedule_id"] == "c9"
        # Review W3: `ids` as on Classic.
        assert result["ids"] == [result["id"]]

    @pytest.mark.asyncio
    async def test_an_unreadable_result_is_unconfirmed(self, hass, monkeypatch):
        entry, home = _wire(monkeypatch, [[("c1", [_options("S1")])]], unreadable=2)
        home.robot.create_schedules = AsyncMock(return_value={"household_schedule_id": "c9"})
        result = await pss._async_create(hass, _call_m(days=["mon"], time=dt.time(8, 15)))
        assert result == {"id": None, "confirmed": False, "ids": [], "household_schedule_id": "c9"}

    @pytest.mark.asyncio
    async def test_no_template_is_a_clear_error(self, hass, monkeypatch):
        _wire(monkeypatch, [[]])
        with pytest.raises(ServiceValidationError, match="no existing schedule"):
            await pss._async_create(hass, _call_m(days=["mon"], time=dt.time(8, 0)))


@pytest.mark.usefixtures('_io')
class TestUpdateService:

    @pytest.mark.asyncio
    async def test_only_the_target_schedule_changes(self, hass, monkeypatch):
        both = [("c1", [_options("S1"), _options("S2", name="Evening")])]
        entry, home = _wire(monkeypatch, [both], unreadable=3)
        result = await pss._async_update(hass, _call_m(name="Renamed"))
        assert result["updated"] == "S1"
        assert home.writes == [("PUT", "c1")]
        assert (home.options("S1")["name"], home.options("S2")["name"]) == ("Renamed", "Evening")
        # Not read back: the schedule as sent, unconfirmed.
        assert (result["id"], result["name"], result["confirmed"]) == ("S1", "Renamed", False)

    @pytest.mark.asyncio
    async def test_it_answers_with_the_schedule_as_stored(self, hass, monkeypatch):
        both = [("c1", [_options("S1"), _options("S2", name="Evening")])]
        stored = [("c1", [_options("S1", name="Stored"), _options("S2")])]
        entry, home = _wire(monkeypatch, [both, both, stored])
        result = await pss._async_update(hass, _call_m(name="Renamed"))
        assert (result["id"], result["name"], result["confirmed"]) == ("S1", "Stored", True)
        assert result["rooms"] == [
            {"id": "map1/11", "name": None, "kind": "room"},
            {"id": "map1/13", "name": None, "kind": "room"},
        ]
        assert (result["mode"], result["pad_wetness"]) == ("vacuum", 1)

    @pytest.mark.asyncio
    async def test_what_another_app_changed_meanwhile_stays(self, hass, monkeypatch):
        """Between our reading and the write it was renamed, and has a field nobody here knows."""
        renamed = _options("S1", name="Renamed in the app").to_json()
        renamed["options"]["brand_new"] = {"x": 0}
        entry, home = _wire(monkeypatch, [[("c1", [_options("S1")])], [("c1", [renamed])]])
        await pss._async_update(hass, _call_m(time=dt.time(6, 45)))
        stored = home.options("S1")
        assert (stored["name"], stored["brand_new"]) == ("Renamed in the app", {"x": 0})
        assert stored["start"] == {"day": [1], "hour": 6, "min": 45}

    @pytest.mark.asyncio
    async def test_a_schedule_id_names_the_schedule(self, hass, monkeypatch):
        """Card I28: the robot as the target, with the schedule's id."""
        entry, home = _wire(monkeypatch, [[("c1", [_options("S1"), _options("S2", name="Evening")])]])
        monkeypatch.setattr(pss, "_schedule_id_from", MagicMock(side_effect=AssertionError))
        result = await pss._async_update(hass, _call_m(schedule_id="S2", name="Late"))
        assert result["updated"] == "S2"
        assert home.options("S2")["name"] == "Late"

    @pytest.mark.asyncio
    async def test_a_schedule_gone_before_the_first_read(self, hass, monkeypatch):
        _wire(monkeypatch, [[("c1", [_options("S2")])]])
        with pytest.raises(ServiceValidationError, match="no longer exists"):
            await pss._async_update(hass, _call_m(name="x"))

    @pytest.mark.parametrize("then", [
        [("c1", [_options("S2")])], [("c2", [_options("S1")])],
    ], ids=["schedule", "container"])
    @pytest.mark.parametrize("handler", ["_async_update", "_async_delete"])
    @pytest.mark.asyncio
    async def test_a_schedule_that_vanished_between_reads_is_not_overwritten(
        self, hass, monkeypatch, handler, then,
    ):
        """Another client deleted it while we held the old list: writing
        that list back would resurrect or clobber schedules."""
        entry, home = _wire(monkeypatch, [[("c1", [_options("S1")])], then])
        with pytest.raises(ServiceValidationError) as err:
            await getattr(pss, handler)(hass, _call_m(name="x"))
        assert err.value.translation_key == "schedule_changed_meanwhile"
        assert home.writes == []


def _of(schedule, robot):
    """The schedule as one of `robot`'s (None: the household's)."""
    from dataclasses import replace

    return replace(schedule, options=replace(schedule.options, asset_id=robot))


@pytest.mark.usefixtures('_io')
class TestAnotherRobotsScheduleIsRefused:
    """Card I30: robot A's dashboard, automation, action or calendar
    could change or delete robot B's schedule."""

    @staticmethod
    def _household(target):
        return [("c1", [_options("S0"), target]), ("c2", [_options("S9")])]

    @pytest.mark.asyncio
    async def test_update(self, hass, monkeypatch):
        listed = self._household(_of(_options("S1"), "OTHER"))
        entry, home = _wire(monkeypatch, [listed, listed])
        with pytest.raises(ServiceValidationError) as err:
            await pss._async_update(hass, _call_m(name="x"))
        assert err.value.translation_key == "schedule_other_robot"
        assert err.value.translation_placeholders == {"schedule_id": "S1"}
        assert home.writes == []

    @pytest.mark.asyncio
    async def test_delete(self, hass, monkeypatch):
        listed = self._household(_of(_options("S1"), "OTHER"))
        entry, home = _wire(monkeypatch, [listed, listed])
        with pytest.raises(ServiceValidationError, match="another robot"):
            await pss._async_delete(hass, _call_m())
        assert home.writes == []

    @pytest.mark.asyncio
    async def test_the_calendar_too(self, hass, monkeypatch):
        listed = self._household(_of(_options("S1"), "OTHER"))
        entry, home = _entry(listed)
        entry.runtime_data.blid = "BLID"
        with pytest.raises(ServiceValidationError, match="another robot"):
            await pss.async_delete_schedule_by_id(hass, entry, "S1")
        with pytest.raises(ServiceValidationError, match="another robot"):
            await pss.async_update_schedule_from_calendar(
                hass, entry, "S1", name="x", weekday=1, hour=7, minute=0,
                frequency="WEEKLY", room_ids=[], note="")
        assert home.writes == []

    @pytest.mark.asyncio
    async def test_two_robots_ids_without_this_one_s_refuse_nothing(self, hass, monkeypatch):
        """Independent review 8.12., finding 1: two ids, none of them this
        robot's, may be this robot under an id that reads differently. The
        switches and the calendar show such a schedule as this robot's,
        and what they show is what it may change."""
        listed = [("c1", [_of(_options("S0"), "ABCDEF1234567890"),
                          _of(_options("S1"), "FEDCBA9876543210")])]
        entry, home = _wire(monkeypatch, [listed, listed])
        await pss._async_update(hass, _call_m(name="x"))
        assert home.options("S1")["name"] == "x"

    @pytest.mark.parametrize("robot_id", [None, "OTHER"])
    @pytest.mark.asyncio
    async def test_the_household_s_and_unknown_ones_are_changed(self, hass, monkeypatch, robot_id):
        """None: the household's. "OTHER" alone, with no schedule of this
        robot's beside it: the ids may not compare (Card I31)."""
        target = _of(_options("S1"), robot_id)
        listed = [("c1", [target])] if robot_id else self._household(target)
        entry, home = _wire(monkeypatch, [listed])
        assert (await pss._async_update(hass, _call_m(name="x")))["updated"] == "S1"


@pytest.mark.usefixtures('_io')
class TestCommandShaping:

    def _cmds(self):
        return [{"command": {"regions": [{"region_id": "11", "params": {}}]}},
                {"regions": [{"region_id": "13"}]},      # flat form
                "junk"]

    def test_regions_are_replaced_on_a_copy(self):
        original = self._cmds()
        out = pss._set_regions(original, [{"region_id": "99"}])
        assert [c.get("command", c)["regions"][0]["region_id"] for c in out] == ["99", "99"]
        assert original[0]["command"]["regions"][0]["region_id"] == "11", "the template is untouched"
        assert len(out) == 2, "what is not a command is dropped"

    def test_wetness_is_set_on_every_region_of_a_copy(self):
        original = self._cmds()
        out = pss._apply_wetness(original, 3)
        plates = [r["params"]["padWetness"]["padPlate"] for c in out for r in pss._regions_of(c)]
        assert plates == [3, 3]
        assert "padWetness" not in original[0]["command"]["regions"][0]["params"]


@pytest.mark.usefixtures('_io')
class TestResolveRoomsCoverage:

    def _entry(self):
        entry = make_entry()
        entry.runtime_data.prime_schedule_coordinator = SimpleNamespace(
            room_names={"11": "Kitchen", "13": "Hall"}, room_names_by_map={})
        return entry

    def test_rooms_by_name_ignoring_case_and_by_id(self):
        containers = [("c1", [_options("S1", regions=("11", "13"))])]
        out, _map = pss._resolve_rooms(self._entry(), [" kitchen ", "13"], containers)
        assert [r["region_id"] for r in out] == ["11", "13"]

    def test_room_ids_as_get_schedules_lists_them(self):
        """4.9.0, Card I28: names are not unique (#235); ids are."""
        containers = [("c1", [_options("S1", regions=("11",))])]
        out, on_map = pss._resolve_rooms(self._entry(), ["map1/11", "map1/zid_7", "map1/40"], containers)
        assert on_map == "map1"
        assert [(r["region_id"], r["type"]) for r in out] == [
            ("11", "rid"), ("7", "zid"), ("40", "rid"),
        ]
        assert out[0]["params"]["operatingMode"] == 2, "a known room keeps its settings"

    @pytest.mark.parametrize(("given", "expected"), [
        ([{"id": "map1/11", "name": "Kitchen", "kind": "room"}], ["map1/11"]),
        ("map1/11", ["map1/11"]),
        (["Kitchen"], ["Kitchen"]),
    ])
    def test_the_schema_takes_a_room_as_get_schedules_lists_it(self, given, expected):
        call = pss._UPDATE_SCHEMA({"entity_id": "vacuum.robot", "rooms": given})
        assert call["rooms"] == expected

    def test_the_schema_refuses_a_room_without_an_id(self):
        import voluptuous as vol

        with pytest.raises(vol.Invalid):
            pss._UPDATE_SCHEMA({"entity_id": "vacuum.robot", "rooms": [{"name": "Kitchen"}]})

    def test_an_unknown_room_is_a_clear_error(self):
        containers = [("c1", [_options("S1", regions=("11",))])]
        with pytest.raises(ServiceValidationError):
            pss._resolve_rooms(self._entry(), ["Attic"], containers)


@pytest.mark.usefixtures('_io')
class TestOneTemplatePath:

    @pytest.mark.asyncio
    async def test_an_empty_name_gets_the_default_like_a_missing_one(self, hass, monkeypatch):
        """The action and the calendar shared their template logic as two
        copies, with different ideas of a missing name. One path now."""
        entry, home = _wire(monkeypatch, [[("c1", [_options("S1")])]])
        home.robot.create_schedules = AsyncMock(return_value={"household_schedule_id": "c9"})
        await pss._async_create(hass, _call_m(days=["mon"], time=dt.time(9, 40), name=""))
        assert home.robot.create_schedules.await_args.args[1][0].name == "HA 09:40"


# ── What a schedule-create sends, pinned ── As it was accepted, read back and deleted
# again on a real account. The `options` level is needed; without it the answer is an
# error 500 that names no field. `padWetness` per region is stored.

_FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "schedule_create_confirmed.json"


def _payload() -> dict:
    return json.loads(_FIXTURE.read_text())


class TestOurModelRoundTripsTheConfirmedPayload:
    def test_nothing_is_lost_or_added(self):
        """The one property that matters for building a create service:
        what we parse and re-serialise has to equal what the server
        accepted."""
        from roombapy_prime.models.schedules_dnd import ScheduleOptions

        sent = _payload()["sent"]
        assert ScheduleOptions.from_json(sent).to_json() == sent

    def test_the_wrapper_key_and_the_verb_share_a_name(self):
        """A command comes as `{"command": {...}}`, and the object inside has a
        `command` too, the verb "start". Whether it is wrapped is seen by the type,
        not by the key."""
        from roombapy_prime.models.schedules_dnd import ScheduleOptions

        options = ScheduleOptions.from_json(_payload()["sent"])
        inner = options.commands[0]

        assert inner["command"] == "start"
        assert isinstance(options.to_json()["commands"][0]["command"], dict)


class TestWhatTheServerSuppliesItself:
    def test_the_fields_we_must_not_send(self):
        """Each of these was once suspected of causing the 500.
        `created_time` really is server-assigned -- the response carried
        a fresh stamp, not the copied one."""
        assert set(_payload()["server_added"]) == {
            "created_time", "is_smart_clean_fav", "schedule_id"
        }

    def test_the_schedule_id_is_derived_from_the_container(self):
        """Third independent confirmation: container id plus a
        four-character suffix."""
        data = _payload()

        assert data["schedule_id_returned"].startswith(data["container_id"] + "_")


class TestPerRegionWetnessIsStorable:
    """Open until this run. The AutoWash work established that regions
    override the global setting, but not whether a per-region write
    sticks -- and this server accepts-and-ignores in at least one other
    place.
    """

    def _regions(self) -> list[dict]:
        return _payload()["sent"]["commands"][0]["command"]["regions"]

    def test_every_region_carries_its_own_wetness(self):
        regions = self._regions()

        assert len(regions) == 5
        for region in regions:
            assert region["params"]["padWetness"] == {"padPlate": 1}

    def test_the_value_was_chosen_to_be_distinguishable(self):
        """1 against a global of 3 and a stored per-region 2. A round
        number matching what was already there would have proved
        nothing."""
        assert {r["params"]["padWetness"]["padPlate"] for r in self._regions()} == {1}

    def test_the_region_parameter_set(self):
        """Four keys, and this is the full confirmed set -- anything a
        service offers beyond them would be invented."""
        for region in self._regions():
            assert set(region["params"]) == {
                "operatingMode", "suctionLevel", "twoPass", "padWetness"
            }


class TestTheCommandLevelFields:
    def _command(self) -> dict:
        return _payload()["sent"]["commands"][0]["command"]

    def test_only_routine_modified_is_passed_as_a_command_param(self):
        """Matches the app's own `onlyUserModifiableParams()`, which
        keeps exactly this one key. Everything else about the job lives
        on the regions."""
        assert self._command()["params"] == {"routine_modified": True}

    def test_the_map_is_named_twice_and_both_are_needed(self):
        command = self._command()

        assert command["p2map_id"]
        assert command["user_p2mapv_id"]

    def test_select_all_is_false_when_regions_are_listed(self):
        command = self._command()

        assert command["select_all"] is False
        assert command["regions"]


@pytest.mark.parametrize("schema", [pss._CREATE_SCHEMA, pss._UPDATE_SCHEMA])
@pytest.mark.parametrize("given", ["bi_weekly", "BI_WEEKLY"])
def test_frequency_in_either_case(schema, given):
    """The action editor sends the lower-case choice it can translate;
    automations written with the upper-case name keep working."""
    call = {
        "entity_id": "vacuum.robot", "days": ["mon"], "time": "07:00",
        "frequency": given,
    }
    assert schema(call)["frequency"] == "BI_WEEKLY"


class TestEachGenerationGetsItsOwnWriter:
    """4.9.0, Card I28: the three actions on a Classic robot write its
    own schedule; on a Prime robot, the cloud's."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("service", ["create_schedule", "update_schedule", "delete_schedule"])
    async def test_a_classic_robot(self, hass, monkeypatch, service):
        from custom_components.roomba_plus import classic_schedule_actions as csa
        from custom_components.roomba_plus.const import DOMAIN

        from custom_components.roomba_plus.models import ConnectionType

        classic = make_entry(runtime_data=runtime_data(connection_type=ConnectionType.LOCAL_PUSH))
        monkeypatch.setattr(pss, "entry_for", lambda _h, _e: (classic, None))
        calls = []

        async def _write(_hass, entry, data):
            calls.append((entry, data))
            return {"id": "mon"}

        action = {"create_schedule": "async_create", "update_schedule": "async_update",
                  "delete_schedule": "async_delete"}[service]
        monkeypatch.setattr(csa, action, _write)
        prime_handler = {"create_schedule": "_async_create", "update_schedule": "_async_update",
                         "delete_schedule": "_async_delete"}[service]
        monkeypatch.setattr(pss, prime_handler, AsyncMock(side_effect=AssertionError))
        monkeypatch.setattr(pss, "register_guarded",
                            lambda h, d, n, handler, **k: h.services.async_register(d, n, handler, **k))
        pss.async_register_schedule_services(hass)
        data = {"entity_id": "vacuum.robot", "schedule_id": "mon"}
        if service == "create_schedule":
            data = {"entity_id": "vacuum.robot", "days": ["mon"], "time": "09:00"}
        result = await hass.services.async_call(DOMAIN, service, data, blocking=True, return_response=True)
        assert result == {"id": "mon"}
        assert calls[0][0] is classic

    @pytest.mark.asyncio
    async def test_a_prime_robot(self, hass, monkeypatch):
        from custom_components.roomba_plus.const import DOMAIN

        from custom_components.roomba_plus.models import ConnectionType

        prime = make_entry(runtime_data=runtime_data(connection_type=ConnectionType.CLOUD_ONLY))
        monkeypatch.setattr(pss, "entry_for", lambda _h, _e: (prime, None))
        monkeypatch.setattr(pss, "_async_delete", AsyncMock(return_value={"deleted": "S1"}))
        monkeypatch.setattr(pss, "register_guarded",
                            lambda h, d, n, handler, **k: h.services.async_register(d, n, handler, **k))
        pss.async_register_schedule_services(hass)
        result = await hass.services.async_call(
            DOMAIN, "delete_schedule", {"entity_id": "switch.s1"}, blocking=True, return_response=True,
        )
        assert result == {"deleted": "S1"}



class TestRoomsReview49:
    """Review of 4.9.0b1: names before ids, ids with their map and type."""

    @staticmethod
    def _entry(room_names=None):
        entry = make_entry()
        entry.runtime_data.prime_schedule_coordinator = SimpleNamespace(room_names=room_names or {}, room_names_by_map={})
        return entry

    def test_a_name_with_a_slash_is_a_name(self):
        """K1: "Kids/Guest" worked by name before 4.9."""
        out, on_map = pss._resolve_rooms(self._entry({"13": "Kids/Guest"}), ["Kids/Guest"], [])
        assert ([r["region_id"] for r in out], on_map) == (["13"], None)

    def test_text_with_a_slash_is_no_id(self):
        """K1: "foo/bar" went out as region "bar"."""
        with pytest.raises(ServiceValidationError) as err:
            pss._resolve_rooms(self._entry(), ["foo/bar"], [])
        assert err.value.translation_key == "schedule_unknown_rooms"

    def test_a_zone_is_not_the_room_of_its_number(self):
        """K3: a schedule holding room 3 made zone 3 go out as that room."""
        containers = [("c1", [_options("S1", regions=("3",))])]
        out, _map = pss._resolve_rooms(self._entry(), ["map1/zid_3"], containers)
        assert (out[0]["region_id"], out[0]["type"]) == ("3", "zid")
        assert "params" not in out[0]

    def test_rooms_of_two_maps_are_refused(self):
        with pytest.raises(ServiceValidationError) as err:
            pss._resolve_rooms(self._entry(), ["map1/3", "map2/4"], [])
        assert err.value.translation_key == "schedule_rooms_two_maps"

    def test_a_room_of_another_map_is_refused_on_update(self):
        """K4, U2: mapB/5 went out as room 5 of the schedule's map."""
        schedule = _options("S1")
        with pytest.raises(ServiceValidationError) as err:
            pss._reshaped_options(schedule.options, {"rooms": ["mapB/5"]}, [("c1", [schedule])], self._entry())
        assert err.value.translation_key == "schedule_rooms_other_map"

    def test_a_whole_home_schedule_takes_no_rooms(self):
        """K8: the rooms were dropped without a word."""
        from roombapy_prime.models.schedules_dnd import HouseholdSchedule

        whole = HouseholdSchedule.from_json({"schedule_id": "W", "options": {
            "enabled": True, "frequency": "WEEKLY", "start": {"day": [1], "hour": 9, "min": 0},
            "commands": [{"command": {"command": "start", "p2map_id": "map1"}}],
        }})
        with pytest.raises(ServiceValidationError) as err:
            pss._reshaped_options(whole.options, {"rooms": ["map1/5"]}, [("c1", [whole])], self._entry())
        assert err.value.translation_key == "schedule_rooms_whole_home"

    @pytest.mark.asyncio
    async def test_create_takes_a_template_on_the_rooms_map(self, monkeypatch):
        """U2: a room of the second floor is created from a schedule of the
        second floor, not from the first schedule of the household."""
        ground = _options("S1")
        upstairs = copy.deepcopy(_options("S2"))
        upstairs.options.commands[0]["p2map_id"] = "map2"
        entry, home = _entry([])
        entry.runtime_data.blid = "BLID"
        home.robot.create_schedules = AsyncMock(return_value={"household_schedule_id": "c9"})
        home.keeps([("c1", [ground, upstairs])])
        await pss._async_create_from_template(
            entry, {"days": ["mon"], "time": dt.time(8, 0), "rooms": ["map2/7"]}, "HA", refresh=False,
        )
        written = home.robot.create_schedules.await_args.args[1][0]
        assert written.commands[0]["p2map_id"] == "map2"
        assert [r["region_id"] for r in written.commands[0]["regions"]] == ["7"]

    @pytest.mark.asyncio
    async def test_create_on_a_map_no_template_has_is_refused(self, monkeypatch):
        entry, home = _entry([])
        entry.runtime_data.blid = "BLID"
        home.keeps([("c1", [_options("S1")])])
        with pytest.raises(ServiceValidationError) as err:
            await pss._async_create_from_template(
                entry, {"days": ["mon"], "time": dt.time(8, 0), "rooms": ["map9/7"]}, "HA", refresh=False,
            )
        assert err.value.translation_key == "schedule_rooms_other_map"
        home.robot.create_schedules.assert_not_awaited()


def _zone_schedule(schedule_id="Z", zone="3"):
    """A schedule cleaning zone `zone` of map1, with its own settings."""
    zoned = copy.deepcopy(_options(schedule_id, regions=(zone,)))
    region = zoned.options.commands[0]["regions"][0]
    region["type"] = "zid"
    region["params"] = {"operatingMode": 1}
    return zoned


def _whole_home(schedule_id="W"):
    from roombapy_prime.models.schedules_dnd import HouseholdSchedule

    return HouseholdSchedule.from_json({"schedule_id": schedule_id, "options": {
        "enabled": True, "frequency": "WEEKLY", "start": {"day": [1], "hour": 9, "min": 0},
        "commands": [{"command": {"command": "start", "p2map_id": "map1"}}],
    }})


class TestRoomsReview49Round2:
    """Second review of 4.9.0b1."""

    @staticmethod
    def _entry(room_names=None):
        entry = make_entry()
        entry.runtime_data.prime_schedule_coordinator = SimpleNamespace(room_names=room_names or {}, room_names_by_map={})
        return entry

    def test_a_zone_given_by_number_stays_a_zone(self):
        """W1: the calendar hands a zone over as its bare number, and a
        zone schedule whose time was edited went out as room 3."""
        zoned = _zone_schedule()
        options = pss._reshaped_options(
            zoned.options, {"rooms": ["3"]}, [("c1", [zoned])], self._entry()
        )
        region = options.commands[0]["regions"][0]
        assert (region["type"], region["params"]) == ("zid", {"operatingMode": 1})

    def test_a_name_is_a_room_and_a_zone_name_a_zone(self):
        """Review R1, R8: the room names hold rooms only, and typed from
        the schedule a room's name became the zone of its number; a zone
        name GET shows was unknown to the actions."""
        zoned = _zone_schedule()
        entry = self._entry({"3": "Kitchen"})
        with patch.object(pss, "prime_zone_names", return_value={"3": "Litter", "9": "Kitchen"}):
            room, _ = pss._resolve_rooms(entry, ["Kitchen"], [("c1", [zoned])], zoned.options.commands)
            zone, _ = pss._resolve_rooms(entry, ["Litter"], [("c1", [zoned])])
        assert (room[0]["region_id"], room[0]["type"]) == ("3", "rid"), "a room of the same name wins"
        assert (zone[0]["region_id"], zone[0]["type"]) == ("3", "zid")

    def test_a_new_schedule_takes_no_type_from_its_template(self):
        """Review R2: the same call made zone 3 or room 3, by template."""
        zoned = _zone_schedule()
        out, _ = pss._resolve_rooms(
            self._entry(), ["3"], [], zoned.options.commands, typed_by_own=False
        )
        assert out[0]["type"] == "rid"

    def test_the_schedule_s_own_region_decides_a_shared_number(self):
        """Room 3 in one schedule, zone 3 in this one: this one's wins;
        elsewhere a number stored as both is a room (K3)."""
        zoned, room = _zone_schedule("Z"), _options("R", regions=("3",))
        containers = [("c1", [room]), ("c2", [zoned])]
        own, _ = pss._resolve_rooms(self._entry(), ["3"], containers, zoned.options.commands)
        other, _ = pss._resolve_rooms(self._entry(), ["3"], containers)
        assert (own[0]["type"], other[0]["type"]) == ("zid", "rid")

    def test_a_zone_id_without_a_map(self):
        """W17: GET lists `zid_3` for a command that names no map."""
        out, on_map = pss._resolve_rooms(self._entry(), ["zid_3"], [])
        assert (out[0]["type"], out[0]["region_id"], on_map) == ("zid", "3", None)

    def test_no_rooms_keeps_a_whole_home_schedule(self):
        """W2: GET lists such a schedule with `rooms: []`; sending that
        back was refused."""
        whole = _whole_home()
        options = pss._reshaped_options(whole.options, {"rooms": []}, [("c1", [whole])], self._entry())
        assert options.commands == whole.options.commands

    def test_no_rooms_does_not_empty_a_room_schedule(self):
        """W2: `regions: []` went out, never tried against the cloud."""
        schedule = _options("S1")
        with pytest.raises(ServiceValidationError) as err:
            pss._reshaped_options(schedule.options, {"rooms": []}, [("c1", [schedule])], self._entry())
        assert err.value.translation_key == "schedule_whole_home_unsupported"

    @pytest.mark.asyncio
    async def test_create_without_rooms_takes_a_whole_home_template(self, monkeypatch):
        entry, home = _entry([])
        entry.runtime_data.blid = "BLID"
        home.robot.create_schedules = AsyncMock(return_value={"household_schedule_id": "c9"})
        home.keeps([("c1", [_options("S1"), _whole_home()])])
        await pss._async_create_from_template(
            entry, {"days": ["mon"], "time": dt.time(8, 0), "rooms": []}, "HA", refresh=False,
        )
        written = home.robot.create_schedules.await_args.args[1][0]
        assert "regions" not in written.commands[0]


class TestRoomsReview49Round2Code:
    """Second review of 4.9.0b1, the code review (S1, S2, S5)."""

    @staticmethod
    def _entry():
        entry = make_entry()
        entry.runtime_data.prime_schedule_coordinator = SimpleNamespace(room_names={"11": "Kitchen"}, room_names_by_map={})
        return entry

    @staticmethod
    def _mode(options, rid="11"):
        return next(r for r in options.commands[0]["regions"] if r["region_id"] == rid)["params"]["operatingMode"]

    @pytest.mark.parametrize("room", ["map1/11", "Kitchen", "11"])
    def test_a_room_keeps_this_schedule_s_settings(self, room):
        """S1: room 11 took its mode from the household's first schedule
        with room 11, so an edit changed this schedule's mode."""
        first, second = _options("S1", regions=("11",)), copy.deepcopy(_options("S2", regions=("11",)))
        second.options.commands[0]["regions"][0]["params"]["operatingMode"] = 4
        options = pss._reshaped_options(
            second.options, {"rooms": [room]}, [("c1", [first, second])], self._entry()
        )
        assert self._mode(options) == 4

    @pytest.mark.parametrize("new", [False, True], ids=["update", "create"])
    @pytest.mark.parametrize("room", ["12", "Hall"])
    def test_a_new_room_takes_a_shape_from_the_schedule_s_map(self, room, new):
        """S1: a name has no map; the schedule's own map is meant, not
        the first schedule anywhere with a room of that number. On an
        update the schedule's own rooms give the shape anyway; a new
        schedule takes it from its map."""
        upstairs = copy.deepcopy(_options("U", regions=("12",)))
        upstairs.options.commands[0]["p2map_id"] = "map2"
        upstairs.options.commands[0]["regions"][0]["params"]["operatingMode"] = 4
        ground = _options("G", regions=("12",))
        target = _options("S", regions=("11",))
        entry = self._entry()
        entry.runtime_data.prime_schedule_coordinator.room_names["12"] = "Hall"
        options = pss._reshaped_options(
            target.options, {"rooms": [room]}, [("c0", [upstairs]), ("c1", [ground, target])], entry,
            new=new,
        )
        assert self._mode(options, "12") == 2

    @pytest.mark.parametrize("handler", ["_async_update", "_async_delete"])
    @pytest.mark.asyncio
    async def test_quiet_hours_are_out_of_reach(self, hass, monkeypatch, handler):
        """S2: by its id an action changed or deleted quiet hours, which
        GET does not list and no switch offers."""
        from dataclasses import replace

        base = _options("Q")
        quiet = replace(base, options=replace(base.options, end=ScheduleTime(day=[1], hour=7, min=0)))
        entry, home = _wire(monkeypatch, [[("cq", [quiet])]])
        with pytest.raises(ServiceValidationError) as err:
            await getattr(pss, handler)(hass, _call_m(schedule_id="Q", name="x"))
        assert err.value.translation_key == "schedule_id_gone"
        assert home.writes == []

    @pytest.mark.asyncio
    async def test_a_calendar_edit_of_a_whole_home_schedule_keeps_it(self, hass, monkeypatch):
        """S5: the calendar finds rooms in the title too, and a schedule
        called "Kitchen first" could no longer be moved."""
        whole = _whole_home("W")
        entry, home = _entry([])
        home.keeps([("c1", [whole])])
        monkeypatch.setattr(pss, "_refresh", AsyncMock())
        await pss.async_update_schedule_from_calendar(
            hass, entry, "W", name="Kitchen first", weekday=1, hour=10, minute=0,
            frequency="WEEKLY", room_ids=["11"], note="",
        )
        written = home.options("W")
        assert written["start"]["hour"] == 10
        assert "regions" not in written["commands"][0]["command"]

    @pytest.mark.parametrize(("title", "name"), [(None, "Weekdays"), ("Mornings", "Mornings")])
    @pytest.mark.asyncio
    async def test_a_calendar_edit_without_a_title_keeps_the_name(self, hass, monkeypatch, title, name):
        from dataclasses import replace

        schedule = _options("S")
        schedule = replace(schedule, options=replace(schedule.options, name="Weekdays"))
        entry, home = _entry([])
        home.keeps([("c1", [schedule])])
        monkeypatch.setattr(pss, "_refresh", AsyncMock())
        await pss.async_update_schedule_from_calendar(
            hass, entry, "S", name=title, weekday=1, hour=10, minute=0,
            frequency="WEEKLY", room_ids=[], note="",
        )
        assert home.options("S")["name"] == name

    @pytest.mark.asyncio
    async def test_a_calendar_edit_without_a_frequency_keeps_the_schedule_s(self, hass, monkeypatch):
        schedule = _options("S")
        entry, home = _entry([])
        home.keeps([("c1", [schedule])])
        monkeypatch.setattr(pss, "_refresh", AsyncMock())
        await pss.async_update_schedule_from_calendar(
            hass, entry, "S", name="x", weekday=1, hour=10, minute=0,
            frequency="", room_ids=[], note="",
        )
        assert home.options("S")["frequency"] == schedule.options.frequency == "WEEKLY"
        assert home.options("S")["start"]["hour"] == 10


@pytest.mark.parametrize("schema", [pss._CREATE_SCHEMA, pss._UPDATE_SCHEMA])
def test_at_least_one_day(schema):
    """Review K5: `days: []` wrote nothing and was answered with another
    schedule."""
    import voluptuous as vol

    with pytest.raises(vol.Invalid):
        schema({"entity_id": "vacuum.robot", "days": [], "time": "07:00"})


class TestTheRobotAsTarget:

    @pytest.mark.asyncio
    async def test_without_a_schedule_id_it_asks_for_one(self, hass, monkeypatch):
        """Review K15, U9: "target the schedule's switch" no longer told all."""
        entry, _home_ = _wire(monkeypatch, [[("c1", [_options("S1")])]])
        monkeypatch.setattr(pss, "_schedule_id_from", MagicMock(side_effect=AssertionError))
        with pytest.raises(ServiceValidationError) as err:
            await pss._async_update(hass, SimpleNamespace(data={"entity_id": "vacuum.robbie", "name": "x"}))
        assert err.value.translation_key == "schedule_id_required"

    @pytest.mark.asyncio
    async def test_delete_by_schedule_id(self, hass, monkeypatch):
        """Review K10, A25."""
        entry, home = _wire(monkeypatch, [[("c1", [_options("S1"), _options("S2")])]])
        monkeypatch.setattr(pss, "_schedule_id_from", MagicMock(side_effect=AssertionError))
        result = await pss._async_delete(
            hass, SimpleNamespace(data={"entity_id": "vacuum.robbie", "schedule_id": "S2"}),
        )
        assert result == {"deleted": "S2"}
        assert home.enabled == {"S1": True}

    @pytest.mark.asyncio
    async def test_the_read_back_goes_to_the_coordinator(self, monkeypatch):
        """Review K10, A13: switches and calendar show the result now."""
        coordinator = MagicMock()
        entry = make_entry(runtime_data=runtime_data(prime_schedule_coordinator=coordinator))
        containers = [("c1", [_options("S1")])]
        monkeypatch.setattr(pss, "async_read_schedule_containers", AsyncMock(return_value=containers))
        assert await pss._read_back(entry) is containers
        coordinator.async_set_updated_data.assert_called_once_with(containers)


class TestARoomAddedTakesTheSchedulesSettings:
    """Card I33: a room added to a schedule took the settings another
    schedule has for it, or none; a kitchen added to a mop-only schedule
    came with the vacuum-only settings of some other schedule."""

    @staticmethod
    def _entry():
        entry = make_entry()
        entry.runtime_data.prime_schedule_coordinator = SimpleNamespace(room_names={}, room_names_by_map={})
        return entry

    @staticmethod
    def _mop_only(schedule_id="MOP", regions=("13",)):
        mop = copy.deepcopy(_options(schedule_id, regions=regions))
        for region in mop.options.commands[0]["regions"]:
            region["params"] = {"operatingMode": 1, "padWetness": {"padPlate": 3}}
        return mop

    def test_an_added_room_cleans_like_the_others(self):
        mop = self._mop_only()
        # Another schedule cleans the kitchen (11), vacuuming.
        vacuum = _options("VAC", regions=("11",))
        options = pss._reshaped_options(
            mop.options, {"rooms": ["map1/13", "map1/11"]},
            [("c1", [vacuum, mop])], self._entry(),
        )
        regions = {r["region_id"]: r["params"] for r in options.commands[0]["regions"]}
        assert regions["11"] == {"operatingMode": 1, "padWetness": {"padPlate": 3}}

    def test_a_room_it_has_keeps_its_own(self):
        mop = self._mop_only(regions=("13", "11"))
        mop.options.commands[0]["regions"][1]["params"] = {"operatingMode": 6}
        options = pss._reshaped_options(
            mop.options, {"rooms": ["map1/11", "map1/13"]}, [("c1", [mop])], self._entry(),
        )
        regions = {r["region_id"]: r["params"] for r in options.commands[0]["regions"]}
        assert regions["11"] == {"operatingMode": 6}

    def test_an_added_zone_does_not_take_another_zones_name(self):
        zoned = _zone_schedule(zone="3")
        zoned.options.commands[0]["regions"][0]["region_name"] = "Rug"
        options = pss._reshaped_options(
            zoned.options, {"rooms": ["map1/zid_3", "map1/zid_4"]}, [("c1", [zoned])], self._entry(),
        )
        added = next(r for r in options.commands[0]["regions"] if r["region_id"] == "4")
        assert (added["type"], added["params"]) == ("zid", {"operatingMode": 1})
        assert "region_name" not in added

    def test_an_added_zone_does_not_take_a_rooms_settings(self):
        """A room's settings are a room's (review of 4.9.0b5, C6)."""
        mop = self._mop_only()
        options = pss._reshaped_options(
            mop.options, {"rooms": ["map1/13", "map1/zid_4"]}, [("c1", [mop])], self._entry(),
        )
        added = next(r for r in options.commands[0]["regions"] if r["region_id"] == "4")
        assert added.get("params") != {"operatingMode": 1, "padWetness": {"padPlate": 3}}

    def test_a_name_is_looked_up_on_the_schedules_map_first(self):
        """Review of 4.9.0b5, C4: "Hall" is 5 on the schedule's map and 2
        on the newest one, which the flat names keep."""
        mop = self._mop_only()
        entry = make_entry()
        entry.runtime_data.prime_schedule_coordinator = SimpleNamespace(
            room_names={"2": "Hall"},
            room_names_by_map={"map1": {"5": "Hall"}, "map2": {"2": "Hall"}},
        )
        options = pss._reshaped_options(
            mop.options, {"rooms": ["Hall"]}, [("c1", [mop])], entry,
        )
        assert [r["region_id"] for r in options.commands[0]["regions"]] == ["5"]

    def test_a_name_only_another_floor_has_is_refused(self):
        """Fixes review of 4.9.0b5, C3: "Attic" is room 9 upstairs; it was
        written as room 9 of the schedule's floor."""
        from homeassistant.exceptions import ServiceValidationError

        mop = self._mop_only()
        entry = make_entry()
        entry.runtime_data.prime_schedule_coordinator = SimpleNamespace(
            room_names={"9": "Attic"},
            room_names_by_map={"map1": {"5": "Hall"}, "map2": {"9": "Attic"}},
        )
        with pytest.raises(ServiceValidationError) as err:
            pss._reshaped_options(mop.options, {"rooms": ["Attic"]}, [("c1", [mop])], entry)
        assert err.value.translation_key == "schedule_rooms_other_map"

    def test_a_new_schedule_keeps_the_households_settings(self):
        """Only an edit: a new schedule's template is any schedule, and
        its settings must not decide the rooms'."""
        mop = self._mop_only()
        vacuum = _options("VAC", regions=("11",))
        options = pss._reshaped_options(
            mop.options, {"rooms": ["map1/11"], "days": ["mon"], "time": dt.time(8, 0)},
            [("c1", [vacuum, mop])], self._entry(), new=True,
        )
        (region,) = options.commands[0]["regions"]
        assert region["params"]["operatingMode"] == 2


class TestPrimeRefusesRoomPasses:
    """Review S4: a Prime schedule has no field for per-room passes or
    gentle mode, so create/update refuse them rather than drop them."""

    def test_room_passes_on_a_prime_target_is_refused(self) -> None:
        call = SimpleNamespace(data={
            "entity_id": "switch.x", "days": ["mon"], "time": dt.time(9, 0),
            "room_passes": [{"name": "Kitchen", "two_pass": True}],
        })
        with pytest.raises(ServiceValidationError) as err:
            pss._refuse_room_passes_on_prime(call)
        assert err.value.translation_key == "schedule_room_passes_cloud_only"

    def test_without_room_passes_nothing_is_refused(self) -> None:
        assert pss._refuse_room_passes_on_prime(
            SimpleNamespace(data={"entity_id": "switch.x", "days": ["mon"]})
        ) is None
        assert pss._refuse_room_passes_on_prime(
            SimpleNamespace(data={"entity_id": "switch.x", "room_passes": []})
        ) is None


# ── A one-time schedule and its date ────────────────────────────────────

from hypothesis import given, strategies as st  # noqa: E402


def _once(stored: dt.date):
    """A one-time schedule at nine that is due on `stored`."""
    from roombapy_prime.models.schedules_dnd import ScheduleDateEntry, ScheduleFrequency, ScheduleTime

    schedule = _options("S1")
    return replace(schedule, options=replace(
        schedule.options, frequency=ScheduleFrequency.ONCE,
        start=ScheduleTime(day=[stored.isoweekday() % 7], hour=9, min=0),
        after=ScheduleDateEntry(year=stored.year, month=stored.month, day_of_month=stored.day, hour=15, min=30),
    ))


def _runs(options, around: dt.date):
    """The dates the calendar shows it on, in the year before and after."""
    from custom_components.roomba_plus.schedule_parser import parse_prime_schedule_occurrences

    middle = dt.datetime.combine(around, dt.time(), dt.UTC)
    year = dt.timedelta(days=366)
    found = parse_prime_schedule_occurrences(
        [SimpleNamespace(schedule_id="S1", options=options)], middle - year, middle + year)
    return [occurrence[0].date() for occurrence in found]


@pytest.mark.usefixtures("_io")
class TestAOneTimeScheduleMovesWithItsDate:
    """Moved by two weeks it came back to its old day, moved a day ahead
    it came a week late: `after` kept the old date."""

    STORED = dt.date(2027, 1, 3)

    @pytest.mark.parametrize("days", [-1, 0, 2, 14])
    @pytest.mark.asyncio
    async def test_an_edit(self, hass, monkeypatch, days):
        entry, home = _wire(monkeypatch, [[("c1", [_once(self.STORED)])]] * 2)
        to = self.STORED + dt.timedelta(days=days)
        await pss.async_update_schedule_from_calendar(
            hass, entry, "S1", name="x", weekday=to.isoweekday() % 7, hour=9, minute=0,
            frequency="ONCE", room_ids=[], note="", on_date=to)
        sent = ScheduleOptions.from_json(home.options("S1"))
        assert _runs(sent, to) == [to]
        kept = days in range(7)
        assert (sent.after.hour, sent.after.min) == ((15, 30) if kept else (0, 0))

    @pytest.mark.asyncio
    async def test_a_new_one_made_from_it(self, hass, monkeypatch):
        entry, home = _entry([("c1", [_once(self.STORED)])])
        to = self.STORED + dt.timedelta(days=20)
        await pss.async_create_schedule_from_calendar(
            hass, entry, name="x", weekday=to.isoweekday() % 7, hour=9, minute=0,
            frequency="ONCE", room_ids=[], note="", on_date=to)
        assert _runs(home.robot.create_schedules.await_args.args[1][0], to) == [to]


_DATES = st.dates(dt.date(2026, 1, 1), dt.date(2028, 1, 1))


@given(stored=_DATES, to=_DATES)
def test_a_moved_one_time_schedule_runs_on_its_new_date(stored, to):
    from roombapy_prime.models.schedules_dnd import ScheduleTime

    moved = replace(_once(stored).options, start=ScheduleTime(day=[to.isoweekday() % 7], hour=9, min=0))

    assert _runs(pss._on_date(moved, to), to) == [to]
