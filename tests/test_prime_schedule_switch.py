"""The switches of Prime schedules. The data comes from real server JSON through
`SchedulesResponse.from_json()`, the call the integration makes:
`SchedulesList.schedules` is `list[dict]`, and a hand-made object with attributes
would pass where the feature makes no switch."""

from __future__ import annotations

from roombapy_prime import CloudError
from tests.config_entries import make_entry
from tests.conftest import hass_mock
from tests.entities import built
from unittest.mock import AsyncMock, MagicMock

import pytest

from roombapy_prime.models.schedules_dnd import (
    HouseholdSchedule,
    ScheduleOptions,
    SchedulesResponse,
    ScheduleTime,
)
from types import SimpleNamespace
from tests.clients import prime_client
from tests.runtime_data import prime_data, runtime_data


def _schedule_json(schedule_id="s1", name="Weekdays", enabled=True, deleted=False,
                   with_options=True):
    """One schedule exactly as the server sends it."""
    entry = {"schedule_id": schedule_id}
    if with_options:
        entry["options"] = {
            "name": name, "enabled": enabled, "deleted": deleted,
            "frequency": "WEEKLY", "start": {"day": [1], "hour": 9, "min": 0},
        }
    return entry


def _response(containers):
    """containers: list of (household_schedule_id, [schedule json, ...])."""
    return SchedulesResponse.from_json({"household_schedules": [
        {"household_schedule_id": container_id, "schedules": list(schedules)}
        for container_id, schedules in containers
    ]})


def _entry(containers=None, raises=False):
    entry = make_entry(runtime_data=prime_data())
    entry.runtime_data.blid = "BLID"
    entry.runtime_data.prime_household_id = "HH"
    robot = entry.runtime_data.prime_robot
    entry.runtime_data.prime_rest = robot
    if raises:
        robot.get_schedules = AsyncMock(side_effect=CloudError("boom"))
    else:
        robot.get_schedules = AsyncMock(
            return_value=_response(containers or [])
        )
    robot.update_schedules = AsyncMock()
    return entry


class TestReadingScheduleContainers:
    """`get_schedules()` has two levels, and a write goes to the outer one. The
    calendar needs only the inner schedules; here the household_schedule_id that
    update_schedules() needs is kept."""

    @pytest.mark.asyncio
    async def test_the_container_id_is_preserved(self):
        from custom_components.roomba_plus.prime_schedule_switch import (
            async_read_schedule_containers,
        )

        entry = _entry([("c1", [_schedule_json("s1")])])

        containers = await async_read_schedule_containers(entry)

        assert containers[0][0] == "c1"
        assert containers[0][1][0].schedule_id == "s1"

    @pytest.mark.asyncio
    async def test_a_failing_call_is_distinguishable_from_an_empty_one(self):
        """None, not [] -- see TestAFailedReadIsNotAnEmptyOne below for
        what depended on telling the two apart."""
        from custom_components.roomba_plus.prime_schedule_switch import (
            async_read_schedule_containers,
        )

        assert await async_read_schedule_containers(_entry(raises=True)) is None

    @pytest.mark.asyncio
    async def test_no_household_id_yields_nothing(self):
        """Reachable early in setup, before household resolution."""
        from custom_components.roomba_plus.prime_schedule_switch import (
            async_read_schedule_containers,
        )

        entry = _entry([("c1", [])])
        entry.runtime_data.prime_household_id = None

        # None: without a household id nothing was asked, so "no
        # schedules" would be a claim this never checked.
        assert await async_read_schedule_containers(entry) is None


class TestTogglingASchedule:
    """update_schedules() takes the COMPLETE list for a container, so
    this is a forced read-modify-write.

    Sending only the changed schedule would delete every other one --
    the same shape as set_virtual_wall, where a partial list silently
    removes the zones it omits."""

    def _switch(self, entry, container="c1", schedule="s1"):
        from custom_components.roomba_plus.prime_schedule_switch import (
            PrimeScheduleSwitch,
        )

        switch = PrimeScheduleSwitch(entry, container, schedule, "Weekdays")
        switch.async_write_ha_state = MagicMock()
        return switch

    @pytest.mark.asyncio
    async def test_turning_off_writes_the_whole_list(self):
        """Two schedules in, two schedules out -- the untouched one must
        survive."""
        entry = _entry([("c1", [
            _schedule_json("s1", enabled=True),
            _schedule_json("s2", name="Saturday", enabled=True),
        ])])

        await self._switch(entry).async_turn_off()

        sent = entry.runtime_data.prime_rest.update_schedules.await_args.args[2]
        assert len(sent) == 2
        assert {s.schedule_id: s.options.enabled for s in sent} == {
            "s1": False, "s2": True,
        }

    @pytest.mark.asyncio
    async def test_turning_on_sets_the_flag(self):
        entry = _entry([("c1", [_schedule_json("s1", enabled=False)])])

        await self._switch(entry).async_turn_on()

        sent = entry.runtime_data.prime_rest.update_schedules.await_args.args[2]
        assert sent[0].options.enabled is True

    @pytest.mark.asyncio
    async def test_the_container_id_is_passed_not_guessed(self):
        entry = _entry([("c-real", [_schedule_json("s1")])])

        await self._switch(entry, container="c-real").async_turn_off()

        assert entry.runtime_data.prime_rest.update_schedules.await_args.args[1] == (
            "c-real"
        )

    @pytest.mark.asyncio
    async def test_a_schedule_deleted_since_setup_is_not_written(self):
        """Writing the list without it would delete it a second time,
        and writing it back unchanged is pointless."""
        entry = _entry([("c1", [_schedule_json("s2")])])

        await self._switch(entry, schedule="s1").async_turn_off()

        entry.runtime_data.prime_rest.update_schedules.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_schedule_whose_state_was_never_sent_is_left_alone(self):
        """Inventing an options object would write defaults for every
        other field of that schedule -- its name, days and commands."""
        entry = _entry([("c1", [_schedule_json("s1", with_options=False)])])

        await self._switch(entry).async_turn_off()

        entry.runtime_data.prime_rest.update_schedules.assert_not_awaited()


class TestSwitchState:
    def _switch(self, entry):
        from custom_components.roomba_plus.prime_schedule_switch import (
            PrimeScheduleSwitch,
        )

        return PrimeScheduleSwitch(entry, "c1", "s1", "Weekdays")

    @pytest.mark.asyncio
    async def test_the_state_is_read_from_the_robot(self):
        entry = _entry([("c1", [_schedule_json("s1", enabled=False)])])
        switch = self._switch(entry)

        await switch.async_update()

        assert switch.is_on is False

    def test_an_unread_switch_is_unavailable_not_off(self):
        """Rendering unknown as off would have someone believe their
        cleaning schedule was disabled."""
        switch = self._switch(_entry())

        assert switch.available is False

    @pytest.mark.asyncio
    async def test_it_becomes_available_once_read(self):
        entry = _entry([("c1", [_schedule_json("s1", enabled=True)])])
        switch = self._switch(entry)

        await switch.async_update()

        assert switch.available is True

    def test_the_unique_id_is_keyed_on_the_schedule_id(self):
        """Not on list position: a schedule deleted in the app shifts
        every index after it, and an index-keyed switch would silently
        start controlling a different routine."""
        switch = self._switch(_entry())

        assert switch.unique_id.endswith("_schedule_s1")


class TestNamingIsTranslated:
    """The name of a schedule is the user's, the word "Schedule" before it is
    translated. That holds for one without a name as well."""

    def _switch(self, name="Weekdays", schedule_id="s1"):
        from custom_components.roomba_plus.prime_schedule_switch import (
            PrimeScheduleSwitch,
        )

        return PrimeScheduleSwitch(_entry(), "c1", schedule_id, name)

    def test_a_translation_key_is_used(self):
        switch = self._switch()

        assert switch.translation_key == "prime_schedule"

    def test_the_user_name_is_a_placeholder(self):
        """So the prefix translates and the name passes through."""
        switch = self._switch("Salle à manger")

        assert switch.translation_placeholders == {"schedule": "Salle à manger"}

    def test_an_unnamed_schedule_falls_back_to_its_id(self):
        """Rather than to an English string. The prefix still translates,
        so a German user sees "Zeitplan – s1" and not "Schedule s1"."""
        switch = self._switch(name="", schedule_id="s7")

        assert switch.translation_placeholders == {"schedule": "s7"}

    def test_the_entity_id_slug_is_locale_independent(self):
        """has_entity_name plus a translation_key makes HA derive the
        entity_id from the TRANSLATED name -- different ids per language
        on first registration. This project has hit that before."""
        assert self._switch(schedule_id="s3").suggested_object_id == "schedule_s3"

    def test_the_slug_does_not_follow_the_schedule_name(self):
        """Renaming a routine in the iRobot app must not rename the
        entity out from under an automation."""
        assert self._switch("Weekdays", "s1").suggested_object_id == (
            self._switch("Renamed entirely", "s1").suggested_object_id
        )

    def test_every_locale_has_the_key(self):
        """A translation_key with no entry renders as the raw key."""
        import json
        from pathlib import Path

        base = Path(__file__).resolve().parent.parent / "custom_components" / "roomba_plus"
        for locale_file in sorted((base / "translations").glob("*.json")):
            switches = json.loads(locale_file.read_text(encoding="utf-8"))["entity"]["switch"]
            assert "prime_schedule" in switches, locale_file.name
            assert "{schedule}" in switches["prime_schedule"]["name"], locale_file.name


class TestScheduleSwitchesDoNotPoll:
    """Each update is a cloud round trip: polled every 30 seconds, three
    schedules made 8,600 requests a day for data that hardly ever changes."""

    @pytest.mark.asyncio
    async def test_the_state_is_read_once_when_added(self, monkeypatch):
        from custom_components.roomba_plus.entity import IRobotEntity
        from custom_components.roomba_plus.prime_schedule_switch import PrimeScheduleSwitch

        monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
        entry = _entry([("c1", [_schedule_json("s1", enabled=True)])])
        entry.runtime_data.prime_schedule_coordinator = None
        switch = PrimeScheduleSwitch(entry, "c1", "s1", "Weekdays")
        switch.hass = hass_mock()
        switch.async_write_ha_state = MagicMock()
        await switch.async_added_to_hass()
        assert switch.is_on is True
        assert switch.should_poll is False
        switch.async_write_ha_state.reset_mock()
        await switch.async_turn_off()
        assert switch.is_on is False
        switch.async_write_ha_state.assert_called_once()


class TestTheSchedulesAreParsedNotReadOffDicts:
    """The schedules are parsed before anyone reads `.schedule_id` or `.options`. A
    dict has neither, and without an error there would be no switch, no state, and a
    write that fails in `s.to_json()`."""

    @pytest.mark.asyncio
    async def test_containers_carry_parsed_schedules(self):
        from roombapy_prime.models.schedules_dnd import HouseholdSchedule

        from custom_components.roomba_plus.prime_schedule_switch import (
            async_read_schedule_containers,
        )

        containers = await async_read_schedule_containers(
            _entry([("c1", [_schedule_json("s1", name="Weekdays")])])
        )

        schedule = containers[0][1][0]
        assert isinstance(schedule, HouseholdSchedule)
        assert schedule.options.name == "Weekdays"

    @pytest.mark.asyncio
    async def test_the_switch_platform_creates_one_switch_per_schedule(self):
        """The end of the chain, and the thing a user would have noticed:
        entities. Asserted through switch.py's own setup, not through the
        reader, because the reader was never the visible symptom."""
        from custom_components.roomba_plus import switch as switch_module
        from custom_components.roomba_plus.models import ConnectionType

        from tests import prime_fixtures

        entry = prime_fixtures.cloud_only_config_entry()
        entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY

        created: list = []
        await switch_module.async_setup_entry(MagicMock(), entry, created.extend)

        names = [type(e).__name__ for e in created]
        assert names.count("PrimeScheduleSwitch") == 2

    @pytest.mark.asyncio
    async def test_writing_back_produces_objects_update_schedules_can_serialise(self):
        """update_schedules() calls .to_json() on every element. Dicts
        raise there -- after the request has already been decided on, so
        the failure would land mid-write rather than at read time."""
        entry = _entry([("c1", [
            _schedule_json("s1"), _schedule_json("s2", name="Saturday"),
        ])])

        await self._turn_off(entry)

        sent = entry.runtime_data.prime_rest.update_schedules.await_args.args[2]
        assert [s.to_json()["schedule_id"] for s in sent] == ["s1", "s2"]
        assert sent[0].to_json()["options"]["enabled"] is False
        assert sent[1].to_json()["options"]["enabled"] is True

    async def _turn_off(self, entry):
        from custom_components.roomba_plus.prime_schedule_switch import (
            PrimeScheduleSwitch,
        )

        switch = PrimeScheduleSwitch(entry, "c1", "s1", "Weekdays")
        switch.async_write_ha_state = MagicMock()
        await switch.async_turn_off()


class TestAFailedReadIsNotAnEmptyOne:
    """A read that failed is not a list with nothing in it. Taken for one, a deleted
    schedule would keep its switch, and a write could be made from a list that was
    never read."""

    def _switch(self, entry):
        from custom_components.roomba_plus.prime_schedule_switch import (
            PrimeScheduleSwitch,
        )

        switch = PrimeScheduleSwitch(entry, "c1", "s1", "Weekdays")
        switch.async_write_ha_state = MagicMock()
        switch._attr_is_on = True
        return switch

    @pytest.mark.asyncio
    async def test_a_failed_read_is_reported_as_failure_not_emptiness(self):
        from custom_components.roomba_plus.prime_schedule_switch import (
            async_read_schedule_containers,
        )

        assert await async_read_schedule_containers(_entry(raises=True)) is None

    @pytest.mark.asyncio
    async def test_an_empty_account_is_reported_as_empty(self):
        from custom_components.roomba_plus.prime_schedule_switch import (
            async_read_schedule_containers,
        )

        assert await async_read_schedule_containers(_entry([])) == []

    @pytest.mark.asyncio
    async def test_a_deleted_schedule_makes_its_switch_unavailable(self):
        """The read succeeded and this schedule was not in it. Showing
        the last known state would keep offering a control for something
        that no longer exists."""
        switch = self._switch(_entry([("c1", [_schedule_json("other")])]))

        await switch.async_update()

        assert switch._attr_is_on is None
        assert switch.available is False

    @pytest.mark.asyncio
    async def test_a_failed_read_keeps_the_last_known_state(self):
        """Deliberately different: a cloud hiccup must not flicker the
        entity out."""
        switch = self._switch(_entry(raises=True))

        await switch.async_update()

        assert switch._attr_is_on is True
        assert switch.available is True

    @pytest.mark.asyncio
    async def test_nothing_is_written_when_the_read_before_it_failed(self):
        """update_schedules() replaces the whole list, so writing one
        built from a failed read deletes schedules."""
        entry = _entry(raises=True)

        await self._switch(entry).async_turn_off()

        entry.runtime_data.prime_rest.update_schedules.assert_not_awaited()


class TestTheSwitchBelongsToTheRobotDevice:
    """The switch belongs to the robot's device. Without device_info the schedules of
    two robots could not be told apart."""

    def _switch(self):
        from tests import prime_fixtures

        from custom_components.roomba_plus.prime_schedule_switch import (
            PrimeScheduleSwitch,
        )

        entry = prime_fixtures.cloud_only_config_entry()
        return PrimeScheduleSwitch(entry, "HS-1", "S-1", "Weekdays")

    def test_it_carries_device_info(self):
        assert self._switch().device_info is not None

    def test_it_uses_the_same_device_as_every_other_prime_entity(self):
        """Identifiers, specifically -- a different one would put these
        switches on a device of their own."""
        from custom_components.roomba_plus.const import DOMAIN

        switch = self._switch()

        assert switch.device_info["identifiers"] == {
            (DOMAIN, f"roomba_plus_{switch._blid}")
        }


class TestConcurrentTogglesDoNotOverwriteEachOther:
    """Two switches of one container at once keep both changes. A write replaces the
    whole list, so each must read what the other wrote. A group that is switched off
    does exactly this."""

    def _setup(self):
        from unittest.mock import AsyncMock

        from roombapy_prime.models.schedules_dnd import SchedulesResponse

        state = {"s1": True, "s2": True}
        writes: list[dict] = []

        async def slow_read(_household_id):
            import asyncio

            await asyncio.sleep(0.01)  # cloud latency is what opens the window
            return SchedulesResponse.from_json({"household_schedules": [{
                "household_schedule_id": "c1",
                "schedules": [
                    {"schedule_id": key, "options": {"enabled": value, "name": key}}
                    for key, value in state.items()
                ],
            }]})

        async def record(_household_id, _container_id, schedules):
            for schedule in schedules:
                state[schedule.schedule_id] = schedule.options.enabled
            writes.append(dict(state))

        entry = make_entry()
        entry.entry_id = "E1"
        entry.runtime_data.blid = "BLID"
        entry.runtime_data.prime_household_id = "HH"
        entry.runtime_data.prime_rest = prime_client()
        entry.runtime_data.prime_rest.get_schedules = AsyncMock(side_effect=slow_read)
        entry.runtime_data.prime_rest.update_schedules = AsyncMock(side_effect=record)
        return entry, state, writes

    def _switch(self, entry, schedule_id):
        from custom_components.roomba_plus.prime_schedule_switch import (
            PrimeScheduleSwitch,
        )

        switch = PrimeScheduleSwitch(entry, "c1", schedule_id, schedule_id)
        switch.async_write_ha_state = MagicMock()
        return switch

    @pytest.mark.asyncio
    async def test_both_changes_survive(self, monkeypatch):
        import asyncio

        # A lock that was waited for belongs to its event loop, and each test has its own.
        monkeypatch.setattr(
            "custom_components.roomba_plus.prime_schedule_switch._CONTAINER_LOCKS", {})
        entry, state, writes = self._setup()

        await asyncio.gather(
            self._switch(entry, "s1").async_turn_off(),
            self._switch(entry, "s2").async_turn_off(),
        )

        assert state == {"s1": False, "s2": False}
        # The second write must have been built on the first one's result,
        # not on the state both read at the start.
        assert writes[-1] == {"s1": False, "s2": False}


class TestTheEntityListFollowsTheScheduleList:
    """A schedule made in the app gets its switch without a reload, and a deleted one
    loses it. The coordinator brings both the state and the list."""

    def _entry_and_add(self, containers):
        from unittest.mock import MagicMock

        from tests import prime_fixtures

        entry = prime_fixtures.cloud_only_config_entry()
        coordinator = entry.runtime_data.prime_schedule_coordinator
        coordinator.data = containers
        listeners: list = []
        coordinator.async_add_listener = MagicMock(
            side_effect=lambda cb: listeners.append(cb) or (lambda: None)
        )
        created: list = []
        return entry, coordinator, listeners, created

    async def _setup(self, entry, created):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus import switch as switch_module

        await switch_module.async_setup_entry(MagicMock(), entry, created.extend)

    @staticmethod
    def _schedules(created):
        """The switch platform also builds carpet boost and settings
        switches; only the schedule ones are under test here."""
        return [e for e in created if type(e).__name__ == "PrimeScheduleSwitch"]

    @pytest.mark.asyncio
    async def test_a_schedule_added_in_the_app_gets_a_switch(self):
        entry, coordinator, listeners, created = self._entry_and_add(
            [("c1", [_parsed("s1")])]
        )
        await self._setup(entry, created)
        assert len(self._schedules(created)) == 1

        # The app gains a schedule; the coordinator picks it up on its
        # next cycle and notifies.
        coordinator.data = [("c1", [_parsed("s1"), _parsed("s2")])]
        for callback in listeners:
            callback()

        assert [e._schedule_id for e in self._schedules(created)] == ["s1", "s2"]

    @pytest.mark.asyncio
    async def test_an_unchanged_refresh_adds_nothing(self):
        """Matched by schedule_id, never by content. The order of
        start.day is not stable between two reads of the same unchanged
        schedule -- comparing content would add duplicates on every
        refresh."""
        entry, coordinator, listeners, created = self._entry_and_add(
            [("c1", [_parsed("s1", days=[4, 3, 1, 2])])]
        )
        await self._setup(entry, created)

        coordinator.data = [("c1", [_parsed("s1", days=[1, 2, 4, 3])])]
        for callback in listeners:
            callback()

        assert len(self._schedules(created)) == 1

    @pytest.mark.asyncio
    async def test_a_failed_first_refresh_still_wires_the_listener(self):
        """A cloud hiccup at startup must not cost the user their
        switches until the next restart -- the next successful refresh
        has to be able to add them."""
        from unittest.mock import AsyncMock

        from homeassistant.exceptions import ConfigEntryNotReady

        entry, coordinator, listeners, created = self._entry_and_add([])
        coordinator.async_config_entry_first_refresh = AsyncMock(
            side_effect=ConfigEntryNotReady("cloud down")
        )
        await self._setup(entry, created)
        assert self._schedules(created) == []

        coordinator.data = [("c1", [_parsed("s1")])]
        for callback in listeners:
            callback()

        assert len(self._schedules(created)) == 1


def _parsed(schedule_id, days=None, enabled=True):
    from roombapy_prime.models.schedules_dnd import HouseholdSchedule

    return HouseholdSchedule.from_json(_schedule_json(
        schedule_id, enabled=enabled,
    ) | {"options": {
        "name": schedule_id, "enabled": enabled, "deleted": False,
        "frequency": "WEEKLY",
        "start": {"day": days or [1], "hour": 9, "min": 0},
    }})


class TestVanishedSchedulesLoseTheirSwitch:
    """A deleted schedule's switch goes. Adding what is missing is only half of it."""

    def _setup(self, containers, ok=True):
        from unittest.mock import MagicMock

        from tests import prime_fixtures

        entry = prime_fixtures.cloud_only_config_entry()
        coordinator = entry.runtime_data.prime_schedule_coordinator
        coordinator.data = containers
        coordinator.last_update_success = ok
        listeners: list = []
        coordinator.async_add_listener = MagicMock(
            side_effect=lambda cb: listeners.append(cb) or (lambda: None)
        )
        return entry, coordinator, listeners

    async def _run(self, entry, registry):
        """Returns the created list and a patch that is still active: the entity
        registry is read when a listener fires, after the setup."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus import switch as switch_module

        created: list = []
        patcher = self._patch_registry(registry)
        patcher.start()
        await switch_module.async_setup_entry(MagicMock(), entry, created.extend)
        return created, patcher

    def addfinalizer(self, patcher):
        self._patchers.append(patcher)

    _patchers: list = []

    def teardown_method(self):
        while self._patchers:
            self._patchers.pop().stop()

    def _registry(self, existing=()):
        """A registry with entries, since the removal reads those: a switch left from
        an earlier run is not in anything this session added."""
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from homeassistant.const import Platform

        registry = MagicMock()
        registry._entries = [
            SimpleNamespace(domain=Platform.SWITCH, unique_id=uid, entity_id=f"switch.{uid}")
            for uid in existing
        ]
        return registry

    @staticmethod
    def _patch_registry(registry):
        from unittest.mock import patch

        from custom_components.roomba_plus import switch as switch_module

        return patch.multiple(
            switch_module.er,
            async_get=lambda _hass: registry,
            async_entries_for_config_entry=lambda _reg, _eid: registry._entries,
        )

    @pytest.mark.asyncio
    async def test_a_schedule_deleted_in_the_app_loses_its_switch(self):
        entry, coordinator, listeners = self._setup(
            [("c1", [_parsed("s1"), _parsed("s2")])]
        )
        blid = entry.runtime_data.blid
        registry = self._registry(
            [f"{blid}_schedule_s1", f"{blid}_schedule_s2"]
        )
        _, patcher = await self._run(entry, registry)
        self.addfinalizer(patcher)

        coordinator.data = [("c1", [_parsed("s1")])]
        for callback in listeners:
            callback()

        removed = [call.args[0] for call in registry.async_remove.call_args_list]
        assert len(removed) == 1
        assert "s2" in removed[0]

    @pytest.mark.asyncio
    async def test_an_orphan_from_a_previous_run_is_removed(self):
        """A switch whose schedule went while Home Assistant was off is removed after
        the restart. It is found in the registry, not in what this session added."""
        entry, _coordinator, _listeners = self._setup([("c1", [_parsed("s1")])])
        blid = entry.runtime_data.blid
        registry = self._registry(
            [f"{blid}_schedule_s1", f"{blid}_schedule_GONE"]
        )

        _, patcher = await self._run(entry, registry)
        self.addfinalizer(patcher)

        removed = [call.args[0] for call in registry.async_remove.call_args_list]
        assert removed == [f"switch.{blid}_schedule_GONE"]

    @pytest.mark.asyncio
    async def test_other_switches_are_left_alone(self):
        """The registry holds every switch this entry owns. Only the ones
        carrying this robot's schedule prefix are ours to remove."""
        entry, _coordinator, _listeners = self._setup([("c1", [_parsed("s1")])])
        blid = entry.runtime_data.blid
        registry = self._registry([
            f"{blid}_schedule_s1",
            f"{blid}_child_lock",
            "OTHERBLID_schedule_s9",
        ])

        _, patcher = await self._run(entry, registry)
        self.addfinalizer(patcher)

        registry.async_remove.assert_not_called()

    async def test_an_entity_of_another_kind_is_left_alone(self):
        from types import SimpleNamespace

        entry, _coordinator, _listeners = self._setup([])
        registry = self._registry()
        registry._entries = [SimpleNamespace(
            domain="button", unique_id=f"{entry.runtime_data.blid}_schedule_run", entity_id="button.run",
        )]

        _, patcher = await self._run(entry, registry)
        self.addfinalizer(patcher)

        registry.async_remove.assert_not_called()

    @pytest.mark.asyncio
    async def test_nothing_is_removed_after_a_failed_refresh(self):
        """The worst thing this file could do. A failed refresh leaves
        the coordinator's data at its last good value, so in practice
        nothing would vanish -- but tying deletion to a flag that says
        "this data is current" is the difference between a rule and a
        coincidence."""
        entry, coordinator, listeners = self._setup(
            [("c1", [_parsed("s1"), _parsed("s2")])]
        )
        registry = self._registry()
        _, patcher = await self._run(entry, registry)
        self.addfinalizer(patcher)

        coordinator.data = []
        coordinator.last_update_success = False
        for callback in listeners:
            callback()

        registry.async_remove.assert_not_called()

    @pytest.mark.asyncio
    async def test_an_unchanged_refresh_removes_nothing(self):
        """The day order is not stable between reads, so a content
        comparison would churn the entity list on every cycle."""
        entry, coordinator, listeners = self._setup(
            [("c1", [_parsed("s1", days=[4, 3, 1, 2])])]
        )
        registry = self._registry()
        created, patcher = await self._run(entry, registry)
        self.addfinalizer(patcher)
        before = len(created)

        coordinator.data = [("c1", [_parsed("s1", days=[1, 2, 4, 3])])]
        for callback in listeners:
            callback()

        registry.async_remove.assert_not_called()
        assert len(created) == before

    @pytest.mark.asyncio
    async def test_a_schedule_can_come_back(self):
        """Removed and made again, a schedule gets a switch again. The registry entry
        stays while the schedule is gone, as in use; without it the code that forgets
        the id would not run."""
        entry, coordinator, listeners = self._setup([("c1", [_parsed("s1")])])
        registry = self._registry([f"{entry.runtime_data.blid}_schedule_s1"])
        created, patcher = await self._run(entry, registry)
        self.addfinalizer(patcher)

        coordinator.data = []
        for callback in listeners:
            callback()
        coordinator.data = [("c1", [_parsed("s1")])]
        for callback in listeners:
            callback()

        schedules = [e for e in created if type(e).__name__ == "PrimeScheduleSwitch"]
        assert len(schedules) == 2


class TestSwitchLabelsTellSchedulesApart:
    """The label is made of the rooms and the start time. The `name` does not help:
    the app sets it to "Regular Schedule" and shows it nowhere."""

    _NAMES = {"13": "Kitchen", "10": "Bathroom", "12": "Hallway",
              "11": "Living room", "14": "Study"}

    def _label(self, regions=(), room_names=None, **kwargs):
        """Built through the parser: ScheduleOptions.from_json() takes the inner dict
        out of `{"command": {"regions": [...]}}`, and a hand-made object would keep
        the wrapper."""
        from roombapy_prime.models.schedules_dnd import HouseholdSchedule

        from custom_components.roomba_plus.prime_schedule_switch import (
            _schedule_label,
        )

        options: dict = {"name": kwargs.get("name")}
        start = kwargs.get("start")
        if start is not None:
            options["start"] = start
        if regions:
            options["commands"] = [{"command": {"regions": [
                {"region_id": r, "type": "rid"} for r in regions
            ]}}]
        if kwargs.get("commands") is not None:
            options["commands"] = kwargs["commands"]
        parsed = HouseholdSchedule.from_json({"schedule_id": "x", "options": options})
        return _schedule_label(
            parsed.options, self._NAMES if room_names is None else room_names
        )

    def test_the_rooms_are_the_label(self):
        assert self._label(
            regions=["13", "10"], name="Regular Schedule",
            start={"day": [1], "hour": 9, "min": 0},
        ) == "Kitchen, Bathroom 09:00"

    def test_two_schedules_covering_different_rooms_read_differently(self):
        """The whole point. Under the old label both of these were
        "Regular Schedule 09:00"."""
        first = self._label(regions=["13", "10"],
                            start={"day": [1], "hour": 9, "min": 0})
        second = self._label(regions=["12", "11"],
                             start={"day": [5], "hour": 9, "min": 0})

        assert first != second

    def test_a_long_room_list_is_cut_short(self):
        """Seven rooms would produce a label nobody can scan in a
        list."""
        assert self._label(
            regions=["13", "10", "12", "11", "14"],
            start={"day": [1], "hour": 15, "min": 45},
        ) == "Kitchen, Bathroom +3 15:45"

    def test_an_unresolvable_region_falls_back_to_the_time(self):
        """A bare "Zone 99" looks like information and is not. The time
        separates schedules better than a region number does."""
        assert self._label(
            regions=["99"], start={"day": [1], "hour": 6, "min": 5}
        ) == "06:05"

    def test_no_rooms_at_all_falls_back_to_the_time(self):
        assert self._label(
            name="Regular Schedule", start={"day": [1], "hour": 7, "min": 30}
        ) == "07:30"

    def test_no_start_time_falls_back_to_the_name(self):
        assert self._label(name="Regular Schedule") == "Regular Schedule"

    def test_a_malformed_command_block_does_not_raise(self):
        """These are raw dicts off the wire, read inside a coordinator
        listener -- an exception here would take the whole switch
        platform down."""
        for commands in ([{"command": "not-a-dict"}],
                         [{"command": {"regions": ["x", 3]}}], [None]):
            assert self._label(
                commands=commands, start={"day": [1], "hour": 9, "min": 0}
            ) == "09:00"

    def test_the_object_id_still_comes_from_the_schedule_id(self):
        """Renaming a routine in the app must not rename the entity out
        from under an automation -- so the label may change freely while
        the slug does not."""
        from tests import prime_fixtures

        from custom_components.roomba_plus.prime_schedule_switch import (
            PrimeScheduleSwitch,
        )

        entry = prime_fixtures.cloud_only_config_entry()
        switch = PrimeScheduleSwitch(entry, "c1", "S-1", "Regular Schedule 15:45")

        assert switch.suggested_object_id == "schedule_S-1"


class TestWeekdaysInTheLabel:
    """The weekdays are in the label, since two schedules can clean the same rooms at
    the same time on other days."""

    _ROOMS = {"13": "Kitchen", "10": "Bathroom", "12": "Hallway",
              "11": "Living room"}
    _DAYS = {0: "Sun", 1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu",
             5: "Fri", 6: "Sat"}

    _DEFAULT = object()

    def _label(self, days, hour, minute, regions, weekday_names=_DEFAULT):
        from roombapy_prime.models.schedules_dnd import HouseholdSchedule

        from custom_components.roomba_plus.prime_schedule_switch import (
            _schedule_label,
        )

        parsed = HouseholdSchedule.from_json({"schedule_id": "x", "options": {
            "name": "Regular Schedule",
            "start": {"day": days, "hour": hour, "min": minute},
            "commands": [{"command": {"regions": [
                {"region_id": r, "type": "rid"} for r in regions
            ]}}],
        }})
        # A sentinel rather than None: None is itself one of the broken
        # inputs under test, and defaulting on it made that case quietly
        # exercise the real table instead.
        return _schedule_label(
            parsed.options, self._ROOMS,
            self._DAYS if weekday_names is self._DEFAULT else weekday_names,
        )

    def test_his_two_colliding_schedules_now_differ(self):
        friday = self._label([5], 9, 0, ["13", "10", "12", "11"])
        weekdays = self._label([3, 1, 2, 4], 9, 0, ["13", "10", "12", "11"])

        assert friday != weekdays
        assert friday == "Kitchen, Bathroom +2 Fri 09:00"
        assert weekdays == "Kitchen, Bathroom +2 Mon-Thu 09:00"

    def test_consecutive_days_collapse_into_a_range(self):
        """Sorted first: the day order is not stable between reads --
        the same untouched schedule came back as [4,3,1,2], then
        [1,2,4,3], then [3,1,2,4]."""
        assert self._label([4, 3, 1, 2], 9, 0, ["13"]) == "Kitchen Mon-Thu 09:00"

    def test_non_consecutive_days_are_listed(self):
        assert self._label([1, 3, 5], 9, 0, ["13"]) == "Kitchen Mon, Wed, Fri 09:00"

    def test_two_days_are_listed_rather_than_ranged(self):
        """"Mon-Tue" is longer than "Mon, Tue" and reads as a span the
        user did not set."""
        assert self._label([1, 2], 9, 0, ["13"]) == "Kitchen Mon, Tue 09:00"

    def test_missing_translations_degrade_to_rooms_and_time(self):
        """A failed translation lookup must cost the days, not the
        entity."""
        assert self._label([5], 9, 0, ["13"], weekday_names={}) == "Kitchen 09:00"

    def test_a_lookup_that_is_not_a_mapping_does_not_raise(self):
        """This runs inside a coordinator listener -- raising here takes
        the whole switch platform down."""
        for broken in (None, "nonsense", {1: 7}, {1: ""}):
            assert self._label([1], 9, 0, ["13"], weekday_names=broken) \
                == "Kitchen 09:00"


class TestTheLabelFollowsTheSchedule:
    """The label follows the schedule: a renamed or changed one shows it without a
    reload."""

    _ROOMS = {"13": "Kitchen", "10": "Bathroom"}
    _DAYS = {1: "Mon", 2: "Tue", 5: "Fri"}

    def _switch_and_apply(self, first, second):
        from roombapy_prime.models.schedules_dnd import HouseholdSchedule

        from custom_components.roomba_plus.prime_schedule_switch import (
            PrimeScheduleSwitch,
        )

        def parsed(options):
            return HouseholdSchedule.from_json({"schedule_id": "S1", "options": options})

        entry = make_entry(runtime_data=prime_data())
        entry.runtime_data.blid = "B"
        coordinator = entry.runtime_data.prime_schedule_coordinator
        coordinator.room_names = self._ROOMS
        coordinator.weekday_names = self._DAYS

        switch = PrimeScheduleSwitch(entry, "c1", "S1", "initial")
        switch._apply([("c1", [parsed(first)])])
        before = switch._attr_translation_placeholders["schedule"]
        switch._apply([("c1", [parsed(second)])])
        return before, switch._attr_translation_placeholders["schedule"]

    def test_a_retimed_schedule_gets_a_new_label(self):
        before, after = self._switch_and_apply(
            {"enabled": True, "start": {"day": [5], "hour": 9, "min": 0}},
            {"enabled": True, "start": {"day": [5], "hour": 15, "min": 30}},
        )

        assert before == "Fri 09:00"
        assert after == "Fri 15:30"

    def test_a_renamed_schedule_gets_a_new_label(self):
        _before, after = self._switch_and_apply(
            {"enabled": True, "name": "old", "start": {"day": [1], "hour": 6, "min": 0}},
            {"enabled": True, "name": "new", "start": {"day": [1], "hour": 6, "min": 0}},
        )

        assert after == "Mon 06:00"

    def test_changed_rooms_change_the_label(self):
        rooms = [{"region_id": "13", "type": "rid"}]
        both = [*rooms, {"region_id": "10", "type": "rid"}]
        before, after = self._switch_and_apply(
            {"enabled": True, "start": {"day": [1], "hour": 9, "min": 0},
             "commands": [{"command": {"regions": rooms}}]},
            {"enabled": True, "start": {"day": [1], "hour": 9, "min": 0},
             "commands": [{"command": {"regions": both}}]},
        )

        assert before == "Kitchen Mon 09:00"
        assert after == "Kitchen, Bathroom Mon 09:00"

    def test_the_unique_id_never_moves(self):
        """A label that follows the schedule must not drag the entity id
        with it -- automations point at the entity."""

        from custom_components.roomba_plus.prime_schedule_switch import (
            PrimeScheduleSwitch,
        )

        entry = make_entry()
        entry.runtime_data.blid = "B"
        switch = PrimeScheduleSwitch(entry, "c1", "S1", "whatever")
        before = switch.unique_id

        switch._refresh_label(type("O", (), {"name": "x", "start": None, "commands": []})())

        assert switch.unique_id == before
        assert switch.suggested_object_id == "schedule_S1"


class TestQuietHoursAreNotCleaningSchedules:
    """Quiet hours come in the same list and get no switch. Toggling writes the whole
    container back, so it would rewrite them from what was parsed."""

    def _switches(self, options):
        from roombapy_prime.models.schedules_dnd import HouseholdSchedule

        from custom_components.roomba_plus.prime_schedule_switch import (
            build_prime_schedule_switches,
        )

        entry = make_entry()
        entry.runtime_data.blid = "BLID"
        parsed = HouseholdSchedule.from_json({"schedule_id": "S1", "options": options})
        return build_prime_schedule_switches(entry, [("C1", [parsed])])

    _CLEAN = {
        "enabled": True, "frequency": "WEEKLY",
        "start": {"day": [1], "hour": 9, "min": 0},
        "commands": [{"command": {"command": "start"}}],
    }

    def test_a_cleaning_schedule_still_gets_a_switch(self):
        assert len(self._switches(self._CLEAN)) == 1

    def test_an_interval_does_not(self):
        """Quiet hours are an interval and carry both ends; a cleaning
        schedule only says when to start."""
        quiet = {
            "enabled": True, "frequency": "WEEKLY",
            "start": {"day": [1, 2, 3, 4, 5], "hour": 6, "min": 15},
            "end": {"day": [1, 2, 3, 4, 5], "hour": 9, "min": 55},
        }

        assert self._switches(quiet) == []

    def test_end_commands_alone_are_enough_to_exclude_it(self):
        entry = {**self._CLEAN, "end_commands": [{"command": {"command": "stop"}}]}

        assert self._switches(entry) == []

    def test_another_robot_s_schedule_is_its_own_robot_s_switch(self):
        """Decided 8.12.: robot A's switch turned robot B's schedule off."""

        from roombapy_prime.models.schedules_dnd import HouseholdSchedule

        from custom_components.roomba_plus.prime_schedule_switch import (
            build_prime_schedule_switches,
        )

        entry = make_entry()
        entry.runtime_data.blid = "0123456789ABCDEF"
        schedules = [
            HouseholdSchedule.from_json({"schedule_id": sid, "options": {**self._CLEAN, **extra}})
            for sid, extra in (("S1", {"robot_id": "0123456789ABCDEF"}),
                               ("S2", {"robot_id": "ABCDEF1234567890"}), ("S3", {}))
        ]
        switches = build_prime_schedule_switches(entry, [("C1", schedules)])
        assert sorted(s._schedule_id for s in switches) == ["S1", "S3"]


# ── Prime schedules, nested and loosely typed ── What cannot be read is skipped, no day
# or time is guessed, and the switch does not crash.

class TestScheduleReaders:

    def test_region_ids_skip_what_is_not_a_command(self):
        from custom_components.roomba_plus.prime_schedule_switch import _schedule_region_ids

        options = SimpleNamespace(commands=[
            "junk",
            {"command": "not a dict either"},
            {"command": {"regions": ["junk", {"region_id": 3}, {"region_id": 3}, {"region_id": 7}]}},
            {"regions": [{"region_id": 9}]},          # command given flat
        ])
        assert _schedule_region_ids(options) == ["3", "7", "9"]

    @pytest.mark.parametrize("days,erwartet", [
        ([0, 1, 2], "Mon-Wed"),        # a run of three collapses
        ([0, 2], "Mon, Wed"),
        (["x"], ""),                    # unreadable day
        ([0, 9], ""),                   # a day without a label: no guess
    ])
    def test_days_are_labelled_only_when_certain(self, days, erwartet):
        from custom_components.roomba_plus.prime_schedule_switch import _schedule_days

        names = {0: "Mon", 1: "Tue", 2: "Wed"}
        options = SimpleNamespace(start=SimpleNamespace(day=days))
        assert _schedule_days(options, names) == erwartet

    @pytest.mark.parametrize("value,erwartet", [
        (None, None),
        (ScheduleTime(day=[], hour=7, min=5), "07:05"),
    ])
    def test_clock_formatting(self, value, erwartet):
        from custom_components.roomba_plus.prime_schedule_switch import _clock

        assert _clock(value) == erwartet

    def test_quiet_hours_are_windows_with_an_end(self):
        from custom_components.roomba_plus.prime_schedule_switch import quiet_hours_windows

        def sched(**opts):
            return HouseholdSchedule(schedule_id="s", options=ScheduleOptions(**opts))

        evening, morning = ScheduleTime(day=[], hour=22, min=30), ScheduleTime(day=[], hour=7, min=0)
        schedules = [
            sched(),
            sched(deleted=True, end=morning, start=evening),
            sched(deleted=False, end=None, start=evening),  # no end
            sched(deleted=False, end=morning, start=evening, enabled=True),
        ]
        windows = quiet_hours_windows([("c1", schedules)])
        assert len(windows) == 1
        assert windows[0]["start"] == "22:30" and windows[0]["end"] == "07:00"


class TestScheduleContainers:

    @pytest.mark.asyncio
    async def test_a_container_without_an_id_is_skipped(self, monkeypatch):
        from roombapy_prime.models import schedules_dnd

        from custom_components.roomba_plus import prime_schedule_switch as pss

        monkeypatch.setattr(schedules_dnd.HouseholdSchedule, "from_json",
                            staticmethod(lambda raw: ("parsed", raw)))
        robot = prime_client()
        robot.get_schedules = AsyncMock(return_value=SimpleNamespace(household_schedules=[
            SimpleNamespace(household_schedule_id=None, schedules=[{"x": 1}]),
            SimpleNamespace(household_schedule_id="c1", schedules=[{"y": 2}]),
        ]))
        entry = make_entry(runtime_data=runtime_data(prime_robot=robot, prime_rest=robot, prime_household_id="h1"))
        containers = await pss.async_read_schedule_containers(entry)
        assert [cid for cid, _ in containers] == ["c1"]


class TestScheduleSwitchEntity:

    def _switch(self, coordinator):
        from custom_components.roomba_plus.prime_schedule_switch import PrimeScheduleSwitch

        s = built(PrimeScheduleSwitch)
        s._config_entry = make_entry()
        s._config_entry.runtime_data.prime_schedule_coordinator = coordinator
        s._container_id, s._schedule_id = "c1", "s1"
        s._refresh_label = MagicMock()
        s.async_write_ha_state = MagicMock()
        s.async_on_remove = MagicMock()
        return s

    def _data(self, enabled):
        return [("c1", [SimpleNamespace(schedule_id="s1", options=SimpleNamespace(enabled=enabled))])]

    @pytest.mark.asyncio
    async def test_it_starts_from_the_coordinators_data(self, monkeypatch):
        from custom_components.roomba_plus.entity import IRobotEntity

        monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
        coordinator = MagicMock(data=self._data(True))
        s = self._switch(coordinator)
        s.async_update = AsyncMock()
        await s.async_added_to_hass()
        assert s._attr_is_on is True
        s.async_update.assert_not_awaited(), "no extra cloud read when data is there"

    def test_a_coordinator_update_is_applied_and_written(self):
        coordinator = MagicMock(data=self._data(False))
        s = self._switch(coordinator)
        s._handle_coordinator_update()
        assert s._attr_is_on is False
        s.async_write_ha_state.assert_called_once()

    def test_a_schedule_that_vanished_is_unknown(self):
        s = self._switch(MagicMock(data=[("other", [])]))
        s._apply([("other", [])])
        assert s._attr_is_on is None


class TestMinutesToClock:
    """Moved here with the quiet-hours rule (4.9.0)."""

    @pytest.mark.parametrize("value,clock", [(0, "00:00"), (22 * 60 + 5, "22:05"), ("x", None), (None, None)])
    def test_minutes_since_midnight(self, value, clock):
        from custom_components.roomba_plus.prime_schedule_switch import _minutes_to_clock

        assert _minutes_to_clock(value) == clock


def test_two_robots_share_their_households_container_lock():
    """4.8.3, review P3: keyed by entry, robot A's presence pause and
    robot B's switch wrote one container at the same time."""
    from custom_components.roomba_plus.prime_schedule_switch import _container_lock

    assert _container_lock("entry_a", "C1") is _container_lock("entry_b", "C1")
    assert _container_lock("entry_a", "C1") is not _container_lock("entry_a", "C2")


class TestAChangeReachesHomeAssistant:
    """@tmendo's Roomba Mini, 4.9.0: a schedule switched off in Home
    Assistant stayed in the next clean and in GET /schedules, and a
    schedule moved from Mon 12:30 to 13:00 kept "Mon 12:30" as the name
    of its switch. On a real entity platform: the name comes from there.
    """

    async def _setup(self, hass, monkeypatch):
        from pytest_homeassistant_custom_component.common import (
            MockConfigEntry,
            MockEntityPlatform,
            MockPlatform,
        )

        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.entity import IRobotEntity
        from custom_components.roomba_plus.prime_coordinator import PrimeScheduleCoordinator
        from custom_components.roomba_plus.prime_schedule_switch import (
            PrimeScheduleSwitch,
            async_read_schedule_containers,
        )

        rest = prime_client()
        rest.get_schedules = AsyncMock(return_value=_response([
            ("c1", [_schedule_json("s1"), _schedule_json("s2")]),
            ("c2", [_schedule_json("s3")]),
        ]))
        rest.update_schedules = AsyncMock()
        entry = MockConfigEntry(domain=DOMAIN, title="Mini", data={"blid": "B"})
        entry.add_to_hass(hass)
        coordinator = PrimeScheduleCoordinator(hass, rest, "B", entry)
        coordinator.weekday_names = {1: "Mon"}
        entry.runtime_data = runtime_data(
            blid="B", prime_household_id="HH", prime_rest=rest,
            prime_schedule_coordinator=coordinator,
        )
        coordinator.async_set_updated_data(await async_read_schedule_containers(entry))
        monkeypatch.setattr(IRobotEntity, "_async_update_device_name", AsyncMock())
        switch = PrimeScheduleSwitch(entry, "c1", "s1", "Mon 09:00")

        async def async_setup_entry(_hass, _entry, async_add_entities):
            async_add_entities([switch])

        platform = MockEntityPlatform(
            hass, domain="switch", platform_name=DOMAIN,
            platform=MockPlatform(async_setup_entry=async_setup_entry),
        )
        assert await platform.async_setup_entry(entry)
        await hass.async_block_till_done()
        return switch, coordinator, rest, entry

    @pytest.mark.asyncio
    async def test_switching_off_reaches_the_coordinator(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        switch, coordinator, rest, _entry_ = await self._setup(hass, monkeypatch)
        reads = rest.get_schedules.await_count

        await switch.async_turn_off()

        assert {
            (cid, s.schedule_id): s.options.enabled
            for cid, items in coordinator.data for s in items
        } == {("c1", "s1"): False, ("c1", "s2"): True, ("c2", "s3"): True}
        assert rest.get_schedules.await_count == reads + 1, "the read before the write only"
        await coordinator.async_shutdown()

    @pytest.mark.asyncio
    async def test_the_shown_name_follows_a_new_time(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        from custom_components.roomba_plus.prime_schedule_switch import (
            async_read_schedule_containers,
        )

        switch, coordinator, rest, entry = await self._setup(hass, monkeypatch)
        assert "Mon 09:00" in hass.states.get(switch.entity_id).attributes["friendly_name"]

        moved = _schedule_json("s1")
        moved["options"]["start"] = {"day": [1], "hour": 13, "min": 0}
        rest.get_schedules.return_value = _response([("c1", [moved])])
        coordinator.async_set_updated_data(await async_read_schedule_containers(entry))
        await hass.async_block_till_done()

        name = hass.states.get(switch.entity_id).attributes["friendly_name"]
        assert "Mon 13:00" in name and "09:00" not in name
        await coordinator.async_shutdown()
