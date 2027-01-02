"""The schedule actions, on each kind of robot, and what the calendar asks of them."""

from __future__ import annotations

from tests.config_entries import make_entry
import asyncio
import copy
import datetime as dt
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.roomba_plus import schedule_actions as actions
from custom_components.roomba_plus.const import DOMAIN
from custom_components.roomba_plus.dock_sleep import DockSleep
from tests.clients import stand_in
from tests.classic_schedules import SchedulingRobot, data_of, quick_robot  # noqa: F401
from tests.prime_household import ROOMS, SchedulingPrime, prime_schedule
from tests.runtime_data import prime_data


pytestmark = pytest.mark.usefixtures("quick_robot")


def _Robot(schedule: dict[str, Any], **kwargs: Any) -> SchedulingRobot:
    return SchedulingRobot(schedule=schedule, **kwargs)


async def _entry(robot: Any, entry_id: str = "e1") -> Any:
    return make_entry(entry_id=entry_id, runtime_data=await data_of(robot))


async def _update(hass: Any, entry: Any, call: dict[str, Any]) -> dict[str, Any]:
    return await actions.async_update(hass, entry, call, call["schedule_id"])


async def _delete(hass: Any, entry: Any, call: dict[str, Any]) -> dict[str, Any]:
    return await actions.async_delete(hass, entry, call["schedule_id"])


LEGACY = {
    "cycle": ["none", "start", "none", "start", "none", "none", "none"],
    "h": [0, 9, 0, 9, 0, 0, 0],
    "m": [0, 30, 0, 30, 0, 0, 0],
}


def _legacy_robot(**kwargs: Any) -> SchedulingRobot:
    return _Robot({"cleanSchedule": copy.deepcopy(LEGACY)}, **kwargs)


def _rooms_robot(**kwargs: Any) -> SchedulingRobot:
    return _Robot({"cleanSchedule2": [
        {"enabled": True, "type": 0, "start": {"day": [1, 3], "hour": 9, "min": 30},
         "cmd": {"command": "start", "pmap_id": "map1", "regions": [{"region_id": "12", "type": "rid"}]}},
        {"enabled": True, "type": 0, "start": {"day": [6], "hour": 10, "min": 0},
         "cmd": {"command": "start"}},
    ]}, **kwargs)


class TestCreate:

    @pytest.mark.asyncio
    async def test_legacy_sets_each_day_and_names_them(self, hass: Any) -> None:
        """One schedule per weekday on `cleanSchedule` (review K7)."""
        robot = _legacy_robot()
        result = await actions.async_create(hass, await _entry(robot), {
            "days": ["fri", "sat"], "time": dt.time(7, 0),
        })
        key, sent = robot.sent[0]
        assert key == "cleanSchedule"
        assert sent["cycle"] == ["none", "start", "none", "start", "none", "start", "start"]
        assert (sent["h"][5], sent["m"][6]) == (7, 0)
        assert (result["id"], result["confirmed"], result["ids"]) == ("fri", True, ["fri", "sat"])

    @pytest.mark.asyncio
    async def test_legacy_keeps_another_day_at_the_same_time_apart(self, hass: Any) -> None:
        """Reviews K7, U3: Friday at Monday's time stays Friday."""
        robot = _legacy_robot()
        result = await actions.async_create(hass, await _entry(robot), {"days": ["fri"], "time": dt.time(9, 30)})
        assert (result["id"], result["ids"]) == ("fri", ["fri"])

    @pytest.mark.parametrize("make", [_legacy_robot, _rooms_robot])
    @pytest.mark.asyncio
    async def test_a_day_that_is_taken_is_refused(self, hass: Any, make: Any) -> None:
        """Card I28: the card never replaces a schedule silently; on both
        formats (review K10, A1)."""
        robot = make()
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_create(hass, await _entry(robot), {"days": ["mon", "wed"], "time": dt.time(7, 0)})
        assert err.value.translation_key == "schedule_day_taken"
        assert err.value.translation_placeholders == {"days": "mon, wed"}
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_taken_days_are_named_monday_first(self, hass: Any) -> None:
        """Review W10: "sun, mon", while the ids count from Monday."""
        robot = _Robot({"cleanSchedule": {
            "cycle": ["start", "start", "none", "none", "none", "none", "none"],
            "h": [9, 9, 0, 0, 0, 0, 0], "m": [0, 0, 0, 0, 0, 0, 0],
        }})
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_create(hass, await _entry(robot), {"days": ["sun", "mon"], "time": dt.time(7, 0)})
        assert err.value.translation_placeholders == {"days": "mon, sun"}

    @pytest.mark.asyncio
    async def test_replace_day_takes_it_over(self, hass: Any) -> None:
        robot = _legacy_robot()
        result = await actions.async_create(hass, await _entry(robot), {
            "days": ["mon"], "time": dt.time(7, 0), "replace_day": True,
        })
        _key, sent = robot.sent[0]
        assert (sent["h"][1], sent["m"][1]) == (7, 0)
        assert result["id"] == "mon"

    @pytest.mark.asyncio
    async def test_a_new_entry_holds_every_day(self, hass: Any) -> None:
        robot = _rooms_robot()
        result = await actions.async_create(hass, await _entry(robot), {
            "days": ["tue", "thu"], "time": dt.time(8, 0), "enabled": False,
        })
        _key, sent = robot.sent[0]
        assert len(sent) == 3
        assert sent[2] == {
            "enabled": False, "type": 0, "start": {"day": [2, 4], "hour": 8, "min": 0},
            "cmd": {"command": "start"},
        }
        assert (result["id"], result["enabled"], result["confirmed"]) == ("tue-thu", False, True)

    @pytest.mark.asyncio
    async def test_replace_day_takes_the_day_out_of_the_other_entry(self, hass: Any) -> None:
        robot = _rooms_robot()
        result = await actions.async_create(hass, await _entry(robot), {
            "days": ["wed"], "time": dt.time(8, 0), "replace_day": True,
        })
        _key, sent = robot.sent[0]
        assert sent[0]["start"]["day"] == [1], "Wednesday left the Monday entry"
        assert sent[0]["cmd"]["regions"], "its rooms stay"
        assert result["ids"] == ["wed"]

    @pytest.mark.asyncio
    async def test_allow_same_day_keeps_both_cleans_three_hours_apart(self, hass: Any) -> None:
        """A second clean on a taken day stays beside the first when it is
        at least the minimum gap away (the firmware spaces them out)."""
        robot = _rooms_robot()
        result = await actions.async_create(hass, await _entry(robot), {
            "days": ["mon"], "time": dt.time(13, 0), "allow_same_day": True,
        })
        _key, sent = robot.sent[0]
        assert len(sent) == 3, "the Monday 9:30 entry is kept, not replaced"
        assert sent[0]["start"]["day"] == [1, 3], "the first Monday entry is untouched"
        assert sent[2]["start"] == {"day": [1], "hour": 13, "min": 0}
        assert result["id"] == "mon"

    @pytest.mark.asyncio
    async def test_allow_same_day_refuses_a_clean_too_close(self, hass: Any) -> None:
        """Under the minimum gap from the day's other clean is refused,
        with nothing sent."""
        robot = _rooms_robot()
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_create(hass, await _entry(robot), {
                "days": ["mon"], "time": dt.time(11, 0), "allow_same_day": True,
            })
        assert err.value.translation_key == "schedule_too_close"
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_allow_same_day_reads_a_time_with_no_minute(self, hass: Any) -> None:
        """An entry whose start leaves `min` out (a zero) is still read
        for the gap, as GET /schedules reads it (review S6)."""
        robot = _Robot({"cleanSchedule2": [
            {"enabled": True, "type": 0, "start": {"day": [1], "hour": 9}, "cmd": {"command": "start"}},
        ]})
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_create(hass, await _entry(robot), {
                "days": ["mon"], "time": dt.time(10, 0), "allow_same_day": True,
            })
        assert err.value.translation_key == "schedule_too_close"
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_the_three_hours_count_the_minutes(self, hass: Any) -> None:
        """Monday has 9:30: 12:15 is 2 h 45 min away, 12:30 just three hours."""
        robot = _rooms_robot()
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_create(hass, await _entry(robot), {
                "days": ["mon"], "time": dt.time(12, 15), "allow_same_day": True,
            })
        assert err.value.translation_placeholders == {"hours": "3"}
        assert robot.sent == []
        await actions.async_create(hass, await _entry(robot), {
            "days": ["mon"], "time": dt.time(12, 30), "allow_same_day": True,
        })
        assert len(robot.sent) == 1

    @pytest.mark.asyncio
    async def test_a_free_day_ignores_allow_same_day(self, hass: Any) -> None:
        """The flag changes nothing when the day is free."""
        robot = _rooms_robot()
        result = await actions.async_create(hass, await _entry(robot), {
            "days": ["tue"], "time": dt.time(8, 0), "allow_same_day": True,
        })
        _key, sent = robot.sent[0]
        assert len(sent) == 3
        assert result["id"] == "tue"

    @pytest.mark.asyncio
    async def test_the_robot_holds_21_entries_at_most(self, hass: Any) -> None:
        full = [{"enabled": True, "start": {"day": [1], "hour": h, "min": 0}} for h in range(21)]
        robot = _Robot({"cleanSchedule2": full})
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_create(hass, await _entry(robot), {"days": ["sun"], "time": dt.time(23, 0)})
        # Its own text (review W10), not an English reason in every language.
        assert err.value.translation_key == "schedule_too_many"
        assert err.value.translation_placeholders == {"max": "21"}

    @pytest.mark.asyncio
    async def test_an_entry_nobody_sees_counts_among_the_21(self, hass: Any) -> None:
        """The robot refuses the whole list, whoever cannot read one of it."""
        full = [{"enabled": True, "start": {"day": [1], "hour": h, "min": 0}} for h in range(20)]
        robot = _Robot({"cleanSchedule2": [*full, {"start": {"day": [], "hour": 9, "min": 0}}]})
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_create(hass, await _entry(robot), {"days": ["sun"], "time": dt.time(23, 0)})
        assert err.value.translation_key == "schedule_too_many"
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_a_sleeping_robot_is_woken_first(self, hass: Any) -> None:
        """Roomba+ has no connection to a robot that it lets sleep in its dock."""
        robot = _rooms_robot()
        entry = await _entry(robot)
        client = entry.runtime_data.roomba
        client._connected = False

        async def wake() -> None:
            robot.attach(client)

        entry.runtime_data.dock_sleep = stand_in(DockSleep, async_know_state=wake)
        result = await actions.async_create(hass, entry, {"days": ["tue"], "time": dt.time(8, 0)})
        assert result["confirmed"]

    @pytest.mark.parametrize(("field", "value"), [
        ("name", "Morning"), ("pad_wetness", 2),
    ])
    @pytest.mark.asyncio
    async def test_a_field_the_format_has_not_is_refused(self, hass: Any, field: str, value: Any) -> None:
        robot = _rooms_robot()
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_create(hass, await _entry(robot), {
                "days": ["tue"], "time": dt.time(8, 0), field: value,
            })
        assert err.value.translation_key == "schedule_field_unsupported"
        assert err.value.translation_placeholders == {"field": field}
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_rooms_are_refused_on_the_legacy_format(self, hass: Any) -> None:
        """The legacy `cleanSchedule` has no room field; the modern one does."""
        robot = _legacy_robot()
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_create(hass, await _entry(robot), {
                "days": ["tue"], "time": dt.time(8, 0), "rooms": ["Kitchen"],
            })
        assert err.value.translation_key == "schedule_field_unsupported"
        assert err.value.translation_placeholders == {"field": "rooms"}
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_only_weekly(self, hass: Any) -> None:
        """Review U5: "cannot store frequency" was untrue -- weekly it does."""
        robot = _rooms_robot()
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_create(hass, await _entry(robot), {
                "days": ["tue"], "time": dt.time(8, 0), "frequency": "MONTHLY",
            })
        assert err.value.translation_key == "schedule_only_weekly"

    @pytest.mark.asyncio
    async def test_a_legacy_day_cannot_be_off(self, hass: Any) -> None:
        robot = _legacy_robot()
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_create(hass, await _entry(robot), {
                "days": ["tue"], "time": dt.time(8, 0), "enabled": False,
            })
        assert err.value.translation_key == "schedule_cannot_be_off"

    @pytest.mark.asyncio
    async def test_no_schedule_no_robot(self, hass: Any) -> None:
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_create(hass, await _entry(_Robot({})), {"days": ["tue"], "time": dt.time(8, 0)})
        assert err.value.translation_key == "no_robot_schedule"
        with pytest.raises(HomeAssistantError) as gone:
            await actions.async_create(hass, await _entry(None), {"days": ["tue"], "time": dt.time(8, 0)})
        assert gone.value.translation_key == "robot_not_connected"

    @pytest.mark.asyncio
    async def test_an_offline_robot_is_said_so_without_its_address(self, hass: Any) -> None:
        """Review K6: the library's message carries the robot's address."""
        robot = _legacy_robot(online=False)
        with pytest.raises(HomeAssistantError) as err:
            await actions.async_create(hass, await _entry(robot), {"days": ["tue"], "time": dt.time(8, 0)})
        assert err.value.translation_key == "robot_not_connected"
        assert "192.0.2" not in str(err.value)


class TestOneWriteAtATime:
    """Review K2: two writes from one read lost one of them, and both
    were answered as confirmed."""

    @pytest.mark.asyncio
    async def test_two_creates_at_once_both_stay(self, hass: Any) -> None:
        robot = _rooms_robot(delay=0.02)
        entry = await _entry(robot)
        first, second = await asyncio.gather(
            actions.async_create(hass, entry, {"days": ["tue"], "time": dt.time(8, 0)}),
            actions.async_create(hass, entry, {"days": ["thu"], "time": dt.time(9, 0)}),
        )
        stored = robot.stored()
        assert [e["start"]["day"] for e in stored] == [[1, 3], [6], [2], [4]]
        assert first["confirmed"] and second["confirmed"]

    @pytest.mark.parametrize("change", [
        {"schedule_id": "mon-wed", "time": dt.time(11, 15)},
        {"schedule_id": "sat"},
    ])
    @pytest.mark.asyncio
    async def test_an_update_or_delete_beside_a_create(self, hass: Any, change: dict[str, Any]) -> None:
        """Review V4: the lock held for update and delete too."""
        robot = _rooms_robot(delay=0.02)
        entry = await _entry(robot)
        write = _update if "time" in change else _delete
        await asyncio.gather(
            actions.async_create(hass, entry, {"days": ["thu"], "time": dt.time(9, 0)}),
            write(hass, entry, change),
        )
        stored = robot.stored()
        assert [4] in [e["start"]["day"] for e in stored], "the create stays"

class TestTheAnswerIsWhatTheRobotStored:
    """Card I29: read back, against a robot that stores otherwise than sent."""

    @pytest.mark.asyncio
    async def test_a_robot_that_moves_the_time(self, hass: Any) -> None:
        def later(value: Any) -> Any:
            stored = copy.deepcopy(value)
            stored[-1]["start"]["min"] = 5
            return stored

        robot = _rooms_robot(store=later)
        result = await actions.async_create(hass, await _entry(robot), {"days": ["tue"], "time": dt.time(8, 0)})
        assert (result["id"], result["time"], result["confirmed"]) == ("tue", "08:05", True), (
            "the time the robot stored, for the card to compare"
        )

    @pytest.mark.asyncio
    async def test_a_robot_that_stores_something_else(self, hass: Any) -> None:
        """It reports a change, but not the new entry (review K10, A23)."""
        def other(value: Any) -> Any:
            stored = copy.deepcopy(value[:-1])
            stored[0]["start"]["min"] = 45
            return stored

        robot = _rooms_robot(store=other)
        result = await actions.async_create(hass, await _entry(robot), {"days": ["tue"], "time": dt.time(8, 0)})
        assert (result["id"], result["time"], result["confirmed"]) == ("tue", "08:00", False)

    @pytest.mark.asyncio
    async def test_a_robot_that_does_not_report_back(self, hass: Any) -> None:
        """Review K10, A2: no report is no confirmation."""
        robot = _rooms_robot(answers=False)
        result = await actions.async_create(hass, await _entry(robot), {"days": ["tue"], "time": dt.time(8, 0)})
        assert (result["id"], result["confirmed"]) == ("tue", False)

    @pytest.mark.asyncio
    async def test_a_robot_that_reports_back_later(self, hass: Any) -> None:
        robot = _rooms_robot(delay=0.02)
        result = await actions.async_create(hass, await _entry(robot), {"days": ["tue"], "time": dt.time(8, 0)})
        assert (result["id"], result["confirmed"]) == ("tue", True)


class TestReview49Round2:
    """Second review of 4.9.0b1 (S6, S7, S15)."""

    @pytest.mark.asyncio
    async def test_an_entry_get_does_not_show_takes_no_day(self, hass: Any) -> None:
        """S6: an entry with no valid time blocked its days and was then
        rewritten by replace_day, though every write leaves it alone."""
        hidden = {"enabled": True, "start": {"day": [1, 2], "hour": 99, "min": 0}}
        robot = _Robot({"cleanSchedule2": [copy.deepcopy(hidden)]})
        await actions.async_create(hass, await _entry(robot), {"days": ["mon"], "time": dt.time(7, 0)})
        _key, sent = robot.sent[0]
        assert sent[0] == hidden

    @pytest.mark.asyncio
    async def test_two_entries_on_a_day_can_each_be_switched(self, hass: Any) -> None:
        """S7: the entry's own days were checked against the other's."""
        robot = _Robot({"cleanSchedule2": [
            {"enabled": True, "start": {"day": [1], "hour": 9, "min": 0}},
            {"enabled": True, "start": {"day": [1], "hour": 18, "min": 0}},
        ]})
        result = await _update(hass, await _entry(robot), {"schedule_id": "mon~2", "enabled": False})
        _key, sent = robot.sent[0]
        assert [(e["start"]["day"], e["enabled"]) for e in sent] == [([1], True), ([1], False)]
        assert result["confirmed"]

    @pytest.mark.asyncio
    async def test_days_over_two_schedules_answer_with_monday(self, hass: Any) -> None:
        """S15: Sunday and Monday answered with Sunday."""
        robot = _legacy_robot()
        result = await actions.async_create(hass, await _entry(robot), {
            "days": ["sun", "tue"], "time": dt.time(6, 0),
        })
        assert result["id"] == "tue"


class TestUpdate:

    @pytest.mark.parametrize(("frequency", "stored"), [(None, 1), ("ONCE", 1), ("WEEKLY", 0)])
    @pytest.mark.asyncio
    async def test_a_one_time_entry_stays_one_until_weekly_is_asked(
        self, hass: Any, frequency: str | None, stored: int
    ) -> None:
        robot = _Robot({"cleanSchedule2": [
            {"enabled": True, "type": 1, "start": {"day": [1], "hour": 9, "min": 0},
             "cmd": {"command": "start"}},
        ]})
        call = {"schedule_id": "mon", "time": dt.time(10, 0)}
        await _update(hass, await _entry(robot), call | ({"frequency": frequency} if frequency else {}))
        ((_key, (entry,)),) = robot.sent
        assert (entry["type"], entry["start"]["hour"]) == (stored, 10)

    @pytest.mark.asyncio
    async def test_the_answer_names_its_rooms_as_get_does(self, hass: Any) -> None:
        """Review W9: the answer had `name: None` where GET has the name."""
        entry = await _entry(_rooms_robot())
        entry.options = {"smart_zone_data": {"12": {"name": "Kitchen"}}}
        result = await _update(hass, entry, {"schedule_id": "mon-wed", "time": dt.time(11, 15)})
        assert [room["name"] for room in result["rooms"]] == ["Kitchen"]

    @pytest.mark.asyncio
    async def test_time_and_off_keep_its_rooms(self, hass: Any) -> None:
        robot = _rooms_robot()
        result = await _update(hass, await _entry(robot), {
            "schedule_id": "mon-wed", "time": dt.time(11, 15), "enabled": False,
        })
        _key, sent = robot.sent[0]
        assert sent[0]["start"] == {"day": [1, 3], "hour": 11, "min": 15}
        assert sent[0]["enabled"] is False
        assert sent[0]["cmd"]["regions"] == [{"region_id": "12", "type": "rid"}]
        assert sent[1]["start"]["day"] == [6], "the other entry is left alone"
        assert (result["id"], result["enabled"], result["confirmed"]) == ("mon-wed", False, True)

    @pytest.mark.asyncio
    async def test_new_days_that_another_entry_holds(self, hass: Any) -> None:
        robot = _rooms_robot()
        with pytest.raises(ServiceValidationError) as err:
            await _update(hass, await _entry(robot), {"schedule_id": "mon-wed", "days": ["sat"]})
        assert err.value.translation_key == "schedule_day_taken"
        await _update(hass, await _entry(robot), {
            "schedule_id": "mon-wed", "days": ["sat"], "replace_day": True,
        })
        _key, sent = robot.sent[0]
        assert [e["start"]["day"] for e in sent] == [[6]], "Saturday's own entry is gone"

    @pytest.mark.asyncio
    async def test_replace_day_takes_a_day_over_at_any_time(self, hass: Any) -> None:
        """The clean it is too close to is the one it replaces."""
        robot = _rooms_robot()
        await _update(hass, await _entry(robot), {
            "schedule_id": "sat", "days": ["sat", "mon"], "time": dt.time(8, 0),
            "replace_day": True})
        assert [e["start"]["day"] for e in robot.sent[-1][1]] == [[3], [1, 6]]

    @pytest.mark.asyncio
    async def test_replace_day_without_a_new_time_asks_for_no_gap(self, hass: Any) -> None:
        """Two cleans an hour apart, made elsewhere: one can be switched off."""
        robot = _rooms_robot()
        robot.schedule["cleanSchedule2"][1]["start"] = {"day": [1, 6], "hour": 10, "min": 0}
        await _update(hass, await _entry(robot), {
            "schedule_id": "mon-sat", "enabled": False, "replace_day": True})
        assert robot.sent[-1][1][1]["enabled"] is False

    @pytest.mark.asyncio
    async def test_allow_same_day_adds_a_day_beside_another_entry(self, hass: Any) -> None:
        """With the flag, a schedule can gain a day another holds, when
        its time is far enough from that day's other clean."""
        robot = _rooms_robot()
        result = await _update(hass, await _entry(robot), {
            "schedule_id": "sat", "days": ["sat", "mon"], "time": dt.time(14, 0),
            "allow_same_day": True,
        })
        _key, sent = robot.sent[0]
        assert len(sent) == 2, "the Monday 9:30 entry is kept"
        assert sent[0]["start"]["day"] == [1, 3], "it keeps Monday and Wednesday"
        assert result["id"] == "mon-sat"

    @pytest.mark.asyncio
    async def test_allow_same_day_will_not_move_a_clean_too_close(self, hass: Any) -> None:
        """The flag still refuses a time under the minimum gap."""
        robot = _rooms_robot()
        with pytest.raises(ServiceValidationError) as err:
            await _update(hass, await _entry(robot), {
                "schedule_id": "sat", "days": ["sat", "mon"], "time": dt.time(11, 0),
                "allow_same_day": True,
            })
        assert err.value.translation_key == "schedule_too_close"
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_moving_only_the_time_next_to_a_same_day_clean_is_refused(self, hass: Any) -> None:
        """Gap fix: the three-hour check runs on a shared day even when no
        day is gained. Moving one of two Monday cleans next to the other is
        refused, even with allow_same_day."""
        robot = _Robot({"cleanSchedule2": [
            {"enabled": True, "type": 0, "start": {"day": [1], "hour": 9, "min": 0}},
            {"enabled": True, "type": 0, "start": {"day": [1], "hour": 18, "min": 0}},
        ]})
        with pytest.raises(ServiceValidationError) as err:
            await _update(hass, await _entry(robot), {
                "schedule_id": "mon~2", "time": dt.time(10, 0), "allow_same_day": True,
            })
        assert err.value.translation_key == "schedule_too_close"
        assert robot.sent == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("change", "days"), [
        ({"days": ["mon"]}, [1]),
        ({"days": ["mon", "tue", "thu"]}, [1, 2, 4]),
        ({"enabled": False}, [1, 2]),
    ])
    async def test_a_pair_the_app_put_close_can_change_its_days(
        self, hass: Any, change: dict[str, Any], days: list[int]
    ) -> None:
        """Card I36: the call brings nothing closer, so nothing is refused."""
        robot = _Robot({"cleanSchedule2": [
            {"enabled": True, "type": 0, "start": {"day": [1, 2], "hour": 9, "min": 0}},
            {"enabled": True, "type": 0, "start": {"day": [1, 2], "hour": 10, "min": 0}},
        ]})
        await _update(hass, await _entry(robot), {"schedule_id": "mon-tue~2", **change})
        _key, sent = robot.sent[0]
        assert [e["start"]["day"] for e in sent] == [[1, 2], days]

    @pytest.mark.asyncio
    async def test_moving_the_time_far_enough_keeps_both_same_day_cleans(self, hass: Any) -> None:
        """The same move is allowed when it stays at least three hours away,
        and the day's other clean is kept."""
        robot = _Robot({"cleanSchedule2": [
            {"enabled": True, "type": 0, "start": {"day": [1], "hour": 9, "min": 0}},
            {"enabled": True, "type": 0, "start": {"day": [1], "hour": 18, "min": 0}},
        ]})
        result = await _update(hass, await _entry(robot), {
            "schedule_id": "mon~2", "time": dt.time(13, 0), "allow_same_day": True,
        })
        _key, sent = robot.sent[0]
        assert [(e["start"]["day"], e["start"]["hour"]) for e in sent] == [([1], 9), ([1], 13)]
        assert result["confirmed"]

    @pytest.mark.asyncio
    async def test_legacy_moves_a_day(self, hass: Any) -> None:
        robot = _legacy_robot()
        result = await _update(hass, await _entry(robot), {
            "schedule_id": "mon", "days": ["tue"], "time": dt.time(8, 0),
        })
        _key, sent = robot.sent[0]
        assert sent["cycle"] == ["none", "none", "start", "start", "none", "none", "none"]
        assert (sent["h"][2], sent["h"][3]) == (8, 9)
        assert result["id"] == "tue"

    @pytest.mark.asyncio
    async def test_legacy_keeps_its_id_when_its_time_meets_another(self, hass: Any) -> None:
        """Review K7: Friday moved to Monday's time stays Friday, and
        Monday stays Monday."""
        schedule = copy.deepcopy(LEGACY)
        schedule["cycle"][5], schedule["h"][5] = "start", 7
        robot = _Robot({"cleanSchedule": schedule})
        result = await _update(hass, await _entry(robot), {"schedule_id": "fri", "time": dt.time(9, 30)})
        assert (result["id"], result["time"]) == ("fri", "09:30")
        assert await _delete(hass, await _entry(robot), {"schedule_id": "mon"}) == {"deleted": "mon"}

    @pytest.mark.asyncio
    async def test_legacy_refuses_a_day_another_holds(self, hass: Any) -> None:
        robot = _legacy_robot()
        with pytest.raises(ServiceValidationError) as err:
            await _update(hass, await _entry(robot), {"schedule_id": "mon", "days": ["wed"]})
        assert err.value.translation_placeholders == {"days": "wed"}

    @pytest.mark.asyncio
    async def test_an_unknown_or_missing_id(self, hass: Any) -> None:
        robot = _rooms_robot()
        with pytest.raises(ServiceValidationError) as err:
            await _update(hass, await _entry(robot), {"schedule_id": "sun"})
        assert err.value.translation_key == "schedule_id_gone"


class TestDelete:

    @pytest.mark.asyncio
    async def test_the_entry_goes(self, hass: Any) -> None:
        robot = _rooms_robot()
        assert await _delete(hass, await _entry(robot), {"schedule_id": "sat"}) == {"deleted": "sat"}
        _key, sent = robot.sent[0]
        assert [e["start"]["day"] for e in sent] == [[1, 3]]

    @pytest.mark.asyncio
    async def test_a_legacy_day_holds_no_cleaning_any_more(self, hass: Any) -> None:
        robot = _legacy_robot()
        await _delete(hass, await _entry(robot), {"schedule_id": "wed"})
        _key, sent = robot.sent[0]
        assert sent["cycle"] == ["none", "start", "none", "none", "none", "none", "none"]
        assert sent["h"][3] == 9, "the time is kept for later"


# -- rooms, the same on every robot that knows them -----------------------------------------


class _Smart:
    """A Classic robot with maps and the same schedule, without an account."""

    first = "mon"

    def __init__(self) -> None:
        self.robot = _Robot({"cleanSchedule2": [
            {"enabled": True, "type": 0, "start": {"day": [1], "hour": 9, "min": 0}, "cmd": {
                "command": "start", "pmap_id": "map1", "ordered": 1, "regions": [
                    {"region_id": "12", "type": "rid", "params": {"noAutoPasses": True, "twoPass": False}}]}},
        ]}, state={"noAutoPasses": True, "twoPass": False})

    def planned(self) -> list[tuple[list[int], int, list[tuple[str, str, Any]]]]:
        return [
            (one["start"]["day"], one["start"]["hour"], [
                (region["type"], region["region_id"], (region.get("params") or {}).get("twoPass"))
                for region in one["cmd"].get("regions") or []])
            for one in self.robot.stored()]


class _Rooms:
    """The rooms of a Classic robot, as its backend names them. A Prime robot has its own."""

    def __init__(self, bare_map: str | None = "map1") -> None:
        self.bare_map = bare_map

    async def available_rooms(self, on_map: str | None = None) -> dict[str, str]:
        return {name: f"{map_id}/{ref}" for map_id, rooms in ROOMS.items()
                for ref, name in rooms.items() if not ref.startswith("zid_")}

    async def zones_by_name(self) -> dict[str, str]:
        return {"Sofa": "map1/zid_3"}


@pytest.fixture(params=["prime", "smart"])
async def either(request: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Each kind of robot that knows rooms: the same call has to do the same."""
    if request.param == "prime":
        return SchedulingPrime()
    robot = _Smart()
    robot.entry = await _entry(robot.robot)
    monkeypatch.setattr(
        "custom_components.roomba_plus.room_cleaning.async_get_room_cleaning_backend",
        lambda *_args: _Rooms())
    return robot


FRIDAY = {"days": ["fri"], "time": dt.time(7, 0)}
MONDAY = ([1], 9, [("rid", "12", False)])


class TestRoomsOnEitherRobot:

    @pytest.mark.parametrize(("rooms", "sent"), [
        (["Hall", " kitchen "], [("rid", "7"), ("rid", "12")]),
        (["map1/12", "map1/zid_3"], [("rid", "12"), ("zid", "3")]),
        (["Sofa", "Hall"], [("zid", "3"), ("rid", "7")]),
        (["Kitchen", "map1/12"], [("rid", "12")]),
    ])
    async def test_a_new_one_cleans_them_in_this_order(self, hass: Any, either: Any, rooms: Any, sent: Any) -> None:
        answer = await actions.async_create(hass, either.entry, {**FRIDAY, "rooms": rooms})
        first, (days, hour, regions) = either.planned()
        assert first == MONDAY, "the other stays"
        assert (days, hour, [one[:2] for one in regions]) == ([5], 7, sent)
        assert answer["confirmed"] and [one["id"] for one in answer["rooms"]] == [
            f"map1/{'zid_' if kind == 'zid' else ''}{rid}" for kind, rid in sent]

    async def test_a_room_can_have_its_own_passes(self, hass: Any, either: Any) -> None:
        await actions.async_create(hass, either.entry, {
            **FRIDAY, "rooms": ["Hall", "Kitchen"], "room_passes": [{"name": "map1/7", "two_pass": True}]})
        assert either.planned()[1][2] == [("rid", "7", True), ("rid", "12", False)], (
            "and the other is cleaned as the robot's schedule has it")

    async def test_a_changed_one_keeps_how_a_room_is_cleaned(self, hass: Any, either: Any) -> None:
        await actions.async_update(hass, either.entry, {
            "rooms": ["Kitchen", "Bath"], "room_passes": [{"name": "Kitchen", "two_pass": True}]}, either.first)
        assert either.planned() == [([1], 9, [("rid", "12", True), ("rid", "3", False)])]
        await actions.async_update(hass, either.entry, {"rooms": ["Kitchen"]}, either.first)
        await actions.async_update(hass, either.entry, {"time": dt.time(10, 0)}, either.first)
        assert either.planned() == [([1], 10, [("rid", "12", True)])]

    async def test_a_number_is_the_room_and_what_it_has_comes_first(self, hass: Any, either: Any) -> None:
        """Sofa is a zone with the number of the Bath."""
        await actions.async_update(hass, either.entry, {"rooms": ["Sofa"]}, either.first)
        await actions.async_update(hass, either.entry, {"rooms": ["3", "map1/3"]}, either.first)
        assert [one[:2] for one in either.planned()[0][2]] == [("zid", "3"), ("rid", "3")]

    @pytest.mark.parametrize(("call", "key", "named"), [
        ({"rooms": ["Nope", "Hall"]}, "schedule_unknown_rooms", {"rooms": "Nope"}),
        ({"rooms": ["map1/12", "map2/12"]}, "schedule_rooms_two_maps", {}),
        ({"room_passes": [{"name": "Hall"}]}, "schedule_room_passes_without_rooms", {}),
        ({"rooms": ["Hall"], "room_passes": [{"name": "Bath", "two_pass": True}]},
         "schedule_room_passes_unknown_room", {"room": "Bath"}),
    ])
    async def test_what_it_cannot_plan_is_refused(
        self, hass: Any, either: Any, call: Any, key: str, named: Any
    ) -> None:
        for act, more in ((actions.async_create, ({**FRIDAY, **call},)),
                          (actions.async_update, (call, either.first))):
            with pytest.raises(ServiceValidationError) as err:
                await act(hass, either.entry, *more)
            assert err.value.translation_key == key
            assert named.items() <= (err.value.translation_placeholders or {}).items()
        assert either.planned() == [MONDAY]

    async def test_replace_day_takes_the_day(self, hass: Any, either: Any) -> None:
        await actions.async_create(hass, either.entry, {
            "days": ["mon"], "time": dt.time(8, 0), "rooms": ["Hall"], "replace_day": True})
        ((days, hour, rooms),) = either.planned()
        assert (days, hour, rooms[0][:2]) == ([1], 8, ("rid", "7"))

    async def test_off_days_and_time(self, hass: Any, either: Any) -> None:
        changed = await actions.async_update(
            hass, either.entry, {"days": ["tue", "sun"], "time": dt.time(18, 30), "enabled": False}, either.first)
        assert (changed["days"], changed["time"], changed["enabled"], changed["confirmed"]) == (
            ["tue", "sun"], "18:30", False, True)
        assert changed["updated"] == either.first

    async def test_deleted(self, hass: Any, either: Any) -> None:
        assert await actions.async_delete(hass, either.entry, either.first) == {"deleted": either.first}
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_delete(hass, either.entry, either.first)
        assert err.value.translation_key == "schedule_id_gone"

    async def test_two_changes_at_once_both_stay(self, hass: Any, either: Any) -> None:
        await asyncio.gather(
            actions.async_create(hass, either.entry, {**FRIDAY, "rooms": ["Hall"]}),
            actions.async_update(hass, either.entry, {"time": dt.time(11, 0)}, either.first))
        assert [one[:2] for one in either.planned()] == [([1], 11), ([5], 7)]

    async def test_a_room_of_another_map_moves_the_schedule_there(self, hass: Any, either: Any) -> None:
        answer = await actions.async_update(hass, either.entry, {"rooms": ["map2/12"]}, either.first)
        assert [one["id"] for one in answer["rooms"]] == ["map2/12"]


async def test_an_empty_list_of_rooms_is_the_whole_home_again(hass: Any) -> None:
    """The text of an entry that names its command in `cmdStr` goes, too."""
    text = "{'command': 'start', 'pmap_id': 'map1', 'regions': [{'region_id': '12', 'type': 'rid'}]}"
    robot = _Robot({"cleanSchedule2": [
        {"enabled": True, "type": 0, "start": {"day": [1], "hour": 9, "min": 30}, "cmdStr": text}]})
    await actions.async_update(hass, await _entry(robot), {"rooms": []}, "mon")
    (entry,) = robot.stored()
    assert entry["cmd"] == {"command": "start"} and "cmdStr" not in entry


async def test_a_robot_without_known_rooms_says_so(hass: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    for backend, key in ((None, "schedule_room_backend_unavailable"),
                         (SimpleNamespace(bare_map=None, available_rooms=AsyncMock(return_value={}),
                                          zones_by_name=AsyncMock(return_value={})), "schedule_no_rooms_configured")):
        monkeypatch.setattr(
            "custom_components.roomba_plus.room_cleaning.async_get_room_cleaning_backend", lambda *_a, one=backend: one)
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_create(hass, await _entry(_rooms_robot()), {**FRIDAY, "rooms": ["Kitchen"]})
        assert err.value.translation_key == key


@pytest.mark.parametrize(("mops", "key"), [(True, None), (False, "schedule_field_unsupported")])
async def test_wetness_needs_a_robot_that_mops(
    hass: Any, monkeypatch: pytest.MonkeyPatch, mops: bool, key: str | None
) -> None:
    monkeypatch.setattr(
        "custom_components.roomba_plus.room_cleaning.async_get_room_cleaning_backend", lambda *_a: _Rooms())
    robot = _rooms_robot(state={"padWetness": {"disposable": 1, "reusable": 1}} if mops else None)
    call = {**FRIDAY, "rooms": ["Kitchen"], "pad_wetness": 3}
    entry = await _entry(robot)
    if key:
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_create(hass, entry, call)
        assert err.value.translation_key == key
        return
    await actions.async_create(hass, entry, call)
    assert robot.sent[0][1][-1]["cmd"]["regions"][0]["params"]["padWetness"] == {"disposable": 3, "reusable": 3}


async def test_once_is_for_every_robot_but_the_old_ones(hass: Any) -> None:
    """An i7 keeps it as `type` 1."""
    robot = _rooms_robot()
    answer = await actions.async_create(hass, await _entry(robot), {**FRIDAY, "frequency": "ONCE"})
    assert (robot.sent[0][1][-1]["type"], answer["frequency"]) == (1, "once")
    with pytest.raises(ServiceValidationError) as err:
        await actions.async_create(hass, await _entry(_legacy_robot()), {**FRIDAY, "frequency": "ONCE"})
    assert err.value.translation_key == "schedule_only_weekly"


# -- Prime ----------------------------------------------------------------------------------


class TestPrime:

    async def test_it_keeps_a_name_and_every_frequency(self, hass: Any) -> None:
        robot = SchedulingPrime()
        answer = await actions.async_create(hass, robot.entry, {
            **FRIDAY, "rooms": ["Hall"], "name": "Hall first", "frequency": "BI_WEEKLY", "pad_wetness": 2})
        assert (answer["name"], answer["frequency"], answer["id"]) == ("Hall first", "bi_weekly", "NEW_1")
        assert answer["household_schedule_id"] == "NEW"
        assert answer["pad_wetness"] == 2
        ((region,),) = [one["command"]["regions"] for one in robot.home.created[0]["commands"]]
        assert region["region_id"] == "7"

    async def test_several_a_day_need_no_flag(self, hass: Any) -> None:
        robot = SchedulingPrime()
        await actions.async_create(hass, robot.entry, {
            "days": ["mon"], "time": dt.time(10, 0), "rooms": ["Hall"]})
        assert [one[:2] for one in robot.planned()] == [([1], 9), ([1], 10)]

    async def test_the_whole_home_needs_one_to_start_from(self, hass: Any) -> None:
        """What the app writes for it was never recorded."""
        robot = SchedulingPrime()
        for act, more in ((actions.async_create, (FRIDAY,)), (actions.async_update, ({"rooms": []}, "S1"))):
            with pytest.raises(ServiceValidationError) as err:
                await act(hass, robot.entry, *more)
            assert err.value.translation_key == "no_schedule_template"
        whole = SchedulingPrime(prime_schedule("S1", 1, 9))
        await actions.async_create(hass, whole.entry, FRIDAY)
        assert whole.planned() == [([1], 9, []), ([5], 7, [])]

    async def test_another_robots_schedule_is_changed_through_that_one(self, hass: Any) -> None:
        robot = SchedulingPrime(prime_schedule("S1", 1, 9, "12"), prime_schedule("S2", 2, 9, "12", robot_id="OTHER"))
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_update(hass, robot.entry, {"enabled": False}, "S2")
        assert err.value.translation_key == "schedule_other_robot"
        assert not robot.home.writes

    async def test_quiet_times_are_out_of_reach(self, hass: Any) -> None:
        robot = SchedulingPrime(prime_schedule("S1", 1, 9, "12"), prime_schedule("Q", 1, 22, end={"hour": 7, "min": 0}))
        with pytest.raises(ServiceValidationError):
            await actions.async_delete(hass, robot.entry, "Q")
        assert not robot.home.writes

    async def test_a_result_that_cannot_be_read_is_unconfirmed(self, hass: Any) -> None:
        robot = SchedulingPrime()
        robot.home.meanwhile = lambda _read: setattr(robot.home, "reading_fails", bool(robot.home.writes))
        answer = await actions.async_update(hass, robot.entry, {"time": dt.time(10, 0)}, "S1")
        assert (answer["id"], answer["time"], answer["confirmed"]) == ("S1", "10:00", False)

    async def test_one_deleted_meanwhile_is_said_so(self, hass: Any) -> None:
        robot = SchedulingPrime()
        robot.home.meanwhile = lambda read: robot.home.keeps([]) if read > 1 else None
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_update(hass, robot.entry, {"time": dt.time(10, 0)}, "S1")
        assert err.value.translation_key == "schedule_changed_meanwhile"

    async def test_gentle_mode_is_for_classic_robots(self, hass: Any) -> None:
        robot = SchedulingPrime()
        with pytest.raises(ServiceValidationError) as err:
            await actions.async_create(hass, robot.entry, {
                **FRIDAY, "rooms": ["Hall"], "room_passes": [{"name": "Hall", "gentle": True}]})
        assert err.value.translation_key == "schedule_gentle_classic_only"
        assert not robot.home.writes


# -- which schedule an action is for --------------------------------------------------------


class TestTheTarget:

    @pytest.fixture
    async def home(self, hass: Any) -> Any:
        """The actions as Home Assistant has them, a Prime robot, and its entities."""
        robot = SchedulingPrime()
        entry = MockConfigEntry(domain=DOMAIN, entry_id="e1", unique_id="BLID")
        entry.add_to_hass(hass)
        entry.runtime_data = robot.entry.runtime_data
        entry.mock_state(hass, ConfigEntryState.LOADED)
        actions.async_register_schedule_services(hass)
        registry = er.async_get(hass)
        for domain, unique_id, name in (
            ("vacuum", "BLID", "robbie"), ("switch", "BLID_schedule_S1", "robbie_s1"),
            ("switch", "BLID_child_lock", "robbie_lock"), ("switch", "OTHER_schedule_S1", "other_s1"),
        ):
            registry.async_get_or_create(
                domain, DOMAIN, unique_id, config_entry=entry, suggested_object_id=name,
                translation_key="prime_schedule" if "schedule" in unique_id else None)
        return robot

    @pytest.mark.parametrize("target", [
        {"entity_id": "switch.robbie_s1"}, {"entity_id": "vacuum.robbie", "schedule_id": "S1"}])
    async def test_by_its_switch_or_its_id(self, hass: Any, home: Any, target: dict[str, str]) -> None:
        answer = await hass.services.async_call(
            DOMAIN, "update_schedule", {**target, "time": "10:30"}, blocking=True, return_response=True)
        assert (answer["updated"], answer["time"], answer["confirmed"]) == ("S1", "10:30", True)
        await hass.services.async_call(DOMAIN, "delete_schedule", target, blocking=True)
        assert home.planned() == []

    async def test_a_room_as_the_list_shows_it_and_a_frequency_in_lower_case(self, hass: Any, home: Any) -> None:
        await hass.services.async_call(DOMAIN, "create_schedule", {
            "entity_id": "vacuum.robbie", "days": ["fri"], "time": "07:00", "frequency": "monthly",
            "rooms": [{"id": "map1/7", "name": "Hall", "two_pass": None}]}, blocking=True)
        assert home.home.created[0]["frequency"] == "MONTHLY"
        assert home.planned()[1][2][0][:2] == ("rid", "7")

    @pytest.mark.parametrize(("target", "key"), [
        ("vacuum.robbie", "schedule_id_required"), ("switch.robbie_lock", "not_a_schedule_switch"),
        ("switch.other_s1", "not_a_schedule_switch"),
    ])
    async def test_what_is_no_schedule_is_refused(self, hass: Any, home: Any, target: str, key: str) -> None:
        with pytest.raises(ServiceValidationError) as err:
            await hass.services.async_call(DOMAIN, "delete_schedule", {"entity_id": target}, blocking=True)
        assert err.value.translation_key == key
        assert home.planned() == [MONDAY]
