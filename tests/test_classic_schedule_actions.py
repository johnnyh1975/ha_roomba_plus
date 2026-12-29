"""The schedule actions on a Classic robot (4.9.0, Card I28, I29)."""

from __future__ import annotations

import asyncio
import copy
import datetime as dt
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from roombapy import RoombaConnectionError

from custom_components.roomba_plus import classic_schedule_actions as csa


class _Robot:
    """A Classic robot that stores what it is sent and reports it back,
    as `store` makes of it, after `delay` seconds."""

    def __init__(
        self, reported: dict[str, Any], store: Any = None, *,
        answers: bool = True, delay: float = 0.0,
    ) -> None:
        self.master_state = {"state": {"reported": reported}}
        self.sent: list[tuple[str, Any]] = []
        self.store = store
        self.answers = answers
        self.delay = delay

    async def set_preference(self, key: str, value: Any) -> None:
        self.sent.append((key, copy.deepcopy(value)))
        if not self.answers:
            return
        stored = self.store(value) if self.store else value

        def _report() -> None:
            self.master_state["state"]["reported"][key] = copy.deepcopy(stored)

        if self.delay:
            asyncio.get_running_loop().call_later(self.delay, _report)
        else:
            _report()


def _entry(robot: Any, entry_id: str = "e1") -> Any:
    return SimpleNamespace(
        entry_id=entry_id, runtime_data=SimpleNamespace(roomba=robot, prime_robot=None),
    )


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(csa, "CONFIRM_S", 0.1)
    monkeypatch.setattr(csa, "_POLL_S", 0.005)


LEGACY = {
    "cycle": ["none", "start", "none", "start", "none", "none", "none"],
    "h": [0, 9, 0, 9, 0, 0, 0],
    "m": [0, 30, 0, 30, 0, 0, 0],
}


def _legacy_robot(**kwargs: Any) -> _Robot:
    return _Robot({"cleanSchedule": copy.deepcopy(LEGACY)}, **kwargs)


def _rooms_robot(**kwargs: Any) -> _Robot:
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
        result = await csa.async_create(hass, _entry(robot), {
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
        result = await csa.async_create(hass, _entry(robot), {"days": ["fri"], "time": dt.time(9, 30)})
        assert (result["id"], result["ids"]) == ("fri", ["fri"])

    @pytest.mark.parametrize("make", [_legacy_robot, _rooms_robot])
    @pytest.mark.asyncio
    async def test_a_day_that_is_taken_is_refused(self, hass: Any, make: Any) -> None:
        """Card I28: the card never replaces a schedule silently; on both
        formats (review K10, A1)."""
        robot = make()
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_create(hass, _entry(robot), {"days": ["mon", "wed"], "time": dt.time(7, 0)})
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
            await csa.async_create(hass, _entry(robot), {"days": ["sun", "mon"], "time": dt.time(7, 0)})
        assert err.value.translation_placeholders == {"days": "mon, sun"}

    @pytest.mark.asyncio
    async def test_replace_day_takes_it_over(self, hass: Any) -> None:
        robot = _legacy_robot()
        result = await csa.async_create(hass, _entry(robot), {
            "days": ["mon"], "time": dt.time(7, 0), "replace_day": True,
        })
        _key, sent = robot.sent[0]
        assert (sent["h"][1], sent["m"][1]) == (7, 0)
        assert result["id"] == "mon"

    @pytest.mark.asyncio
    async def test_a_new_entry_holds_every_day(self, hass: Any) -> None:
        robot = _rooms_robot()
        result = await csa.async_create(hass, _entry(robot), {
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
        result = await csa.async_create(hass, _entry(robot), {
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
        result = await csa.async_create(hass, _entry(robot), {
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
            await csa.async_create(hass, _entry(robot), {
                "days": ["mon"], "time": dt.time(11, 0), "allow_same_day": True,
            })
        assert err.value.translation_key == "schedule_too_close"
        assert err.value.translation_placeholders["days"] == "mon"
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_allow_same_day_reads_a_time_with_no_minute(self, hass: Any) -> None:
        """An entry whose start leaves `min` out (a zero) is still read
        for the gap, as GET /schedules reads it (review S6)."""
        robot = _Robot({"cleanSchedule2": [
            {"enabled": True, "type": 0, "start": {"day": [1], "hour": 9}, "cmd": {"command": "start"}},
        ]})
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_create(hass, _entry(robot), {
                "days": ["mon"], "time": dt.time(10, 0), "allow_same_day": True,
            })
        assert err.value.translation_key == "schedule_too_close"
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_the_three_hours_count_the_minutes(self, hass: Any) -> None:
        """Monday has 9:30: 12:15 is 2 h 45 min away, 12:30 just three hours."""
        robot = _rooms_robot()
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_create(hass, _entry(robot), {
                "days": ["mon"], "time": dt.time(12, 15), "allow_same_day": True,
            })
        assert err.value.translation_placeholders == {"days": "mon", "hours": "3"}
        assert robot.sent == []
        await csa.async_create(hass, _entry(robot), {
            "days": ["mon"], "time": dt.time(12, 30), "allow_same_day": True,
        })
        assert len(robot.sent) == 1

    @pytest.mark.asyncio
    async def test_a_free_day_ignores_allow_same_day(self, hass: Any) -> None:
        """The flag changes nothing when the day is free."""
        robot = _rooms_robot()
        result = await csa.async_create(hass, _entry(robot), {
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
            await csa.async_create(hass, _entry(robot), {"days": ["sun"], "time": dt.time(23, 0)})
        # Its own text (review W10), not an English reason in every language.
        assert err.value.translation_key == "schedule_too_many"
        assert err.value.translation_placeholders == {"max": "21"}

    @pytest.mark.parametrize(("field", "value"), [
        ("name", "Morning"), ("pad_wetness", 2),
    ])
    @pytest.mark.asyncio
    async def test_a_field_the_format_has_not_is_refused(self, hass: Any, field: str, value: Any) -> None:
        robot = _rooms_robot()
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_create(hass, _entry(robot), {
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
            await csa.async_create(hass, _entry(robot), {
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
            await csa.async_create(hass, _entry(robot), {
                "days": ["tue"], "time": dt.time(8, 0), "frequency": "MONTHLY",
            })
        assert err.value.translation_key == "schedule_only_weekly"

    @pytest.mark.asyncio
    async def test_a_legacy_day_cannot_be_off(self, hass: Any) -> None:
        robot = _legacy_robot()
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_create(hass, _entry(robot), {
                "days": ["tue"], "time": dt.time(8, 0), "enabled": False,
            })
        assert err.value.translation_key == "schedule_cannot_be_off"

    @pytest.mark.asyncio
    async def test_no_schedule_no_robot(self, hass: Any) -> None:
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_create(hass, _entry(_Robot({})), {"days": ["tue"], "time": dt.time(8, 0)})
        assert err.value.translation_key == "no_robot_schedule"
        with pytest.raises(ServiceValidationError):
            await csa.async_create(hass, _entry(None), {"days": ["tue"], "time": dt.time(8, 0)})

    @pytest.mark.asyncio
    async def test_an_offline_robot_is_said_so_without_its_address(self, hass: Any) -> None:
        """Review K6: the library's message carries the robot's address."""
        robot = _legacy_robot()

        async def _offline(_key: str, _value: Any) -> None:
            raise RoombaConnectionError("Not connected to Roomba at 192.0.2.10")

        robot.set_preference = _offline  # type: ignore[method-assign]
        with pytest.raises(HomeAssistantError) as err:
            await csa.async_create(hass, _entry(robot), {"days": ["tue"], "time": dt.time(8, 0)})
        assert err.value.translation_key == "robot_not_connected"
        assert "192.0.2" not in str(err.value)


class TestOneWriteAtATime:
    """Review K2: two writes from one read lost one of them, and both
    were answered as confirmed."""

    @pytest.mark.asyncio
    async def test_two_creates_at_once_both_stay(self, hass: Any) -> None:
        robot = _rooms_robot(delay=0.02)
        entry = _entry(robot)
        first, second = await asyncio.gather(
            csa.async_create(hass, entry, {"days": ["tue"], "time": dt.time(8, 0)}),
            csa.async_create(hass, entry, {"days": ["thu"], "time": dt.time(9, 0)}),
        )
        stored = robot.master_state["state"]["reported"]["cleanSchedule2"]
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
        entry = _entry(robot)
        write = csa.async_update if "time" in change else csa.async_delete
        await asyncio.gather(
            csa.async_create(hass, entry, {"days": ["thu"], "time": dt.time(9, 0)}),
            write(hass, entry, change),
        )
        stored = robot.master_state["state"]["reported"]["cleanSchedule2"]
        assert [4] in [e["start"]["day"] for e in stored], "the create stays"

    def test_the_calendar_takes_the_same_lock(self) -> None:
        from custom_components.roomba_plus import calendar as calendar_module
        from custom_components.roomba_plus.classic_schedule_write import schedule_lock

        assert calendar_module.schedule_lock is schedule_lock
        assert schedule_lock("e1") is schedule_lock("e1")
        assert schedule_lock("e1") is not schedule_lock("e2")


class TestTheAnswerIsWhatTheRobotStored:
    """Card I29: read back, against a robot that stores otherwise than sent."""

    @pytest.mark.asyncio
    async def test_a_robot_that_moves_the_time(self, hass: Any) -> None:
        def later(value: Any) -> Any:
            stored = copy.deepcopy(value)
            stored[-1]["start"]["min"] = 5
            return stored

        robot = _rooms_robot(store=later)
        result = await csa.async_create(hass, _entry(robot), {"days": ["tue"], "time": dt.time(8, 0)})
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
        result = await csa.async_create(hass, _entry(robot), {"days": ["tue"], "time": dt.time(8, 0)})
        assert (result["id"], result["time"], result["confirmed"]) == ("tue", "08:00", False)

    @pytest.mark.asyncio
    async def test_a_robot_that_does_not_report_back(self, hass: Any) -> None:
        """Review K10, A2: no report is no confirmation."""
        robot = _rooms_robot(answers=False)
        assert await csa.write_schedule(_entry(robot), "cleanSchedule2", []) is False
        result = await csa.async_create(hass, _entry(robot), {"days": ["tue"], "time": dt.time(8, 0)})
        assert (result["id"], result["confirmed"]) == ("tue", False)

    @pytest.mark.asyncio
    async def test_a_robot_that_reports_back_later(self, hass: Any) -> None:
        robot = _rooms_robot(delay=0.02)
        assert await csa.write_schedule(_entry(robot), "cleanSchedule2", []) is True


class TestReview49Round2:
    """Second review of 4.9.0b1 (S6, S7, S15)."""

    @pytest.mark.asyncio
    async def test_an_entry_get_does_not_show_takes_no_day(self, hass: Any) -> None:
        """S6: an entry with no valid time blocked its days and was then
        rewritten by replace_day, though every write leaves it alone."""
        hidden = {"enabled": True, "start": {"day": [1, 2], "hour": 99, "min": 0}}
        robot = _Robot({"cleanSchedule2": [copy.deepcopy(hidden)]})
        await csa.async_create(hass, _entry(robot), {"days": ["mon"], "time": dt.time(7, 0)})
        _key, sent = robot.sent[0]
        assert sent[0] == hidden

    @pytest.mark.asyncio
    async def test_two_entries_on_a_day_can_each_be_switched(self, hass: Any) -> None:
        """S7: the entry's own days were checked against the other's."""
        robot = _Robot({"cleanSchedule2": [
            {"enabled": True, "start": {"day": [1], "hour": 9, "min": 0}},
            {"enabled": True, "start": {"day": [1], "hour": 18, "min": 0}},
        ]})
        result = await csa.async_update(hass, _entry(robot), {"schedule_id": "mon~2", "enabled": False})
        _key, sent = robot.sent[0]
        assert [(e["start"]["day"], e["enabled"]) for e in sent] == [([1], True), ([1], False)]
        assert result["confirmed"]

    @pytest.mark.asyncio
    async def test_days_over_two_schedules_answer_with_monday(self, hass: Any) -> None:
        """S15: Sunday and Monday answered with Sunday."""
        robot = _legacy_robot()
        result = await csa.async_create(hass, _entry(robot), {
            "days": ["sun", "tue"], "time": dt.time(6, 0),
        })
        assert result["id"] == "tue"


class TestUpdate:

    @pytest.mark.asyncio
    async def test_the_answer_names_its_rooms_as_get_does(self, hass: Any) -> None:
        """Review W9: the answer had `name: None` where GET has the name."""
        entry = _entry(_rooms_robot())
        entry.options = {"smart_zone_data": {"12": {"name": "Kitchen"}}}
        result = await csa.async_update(hass, entry, {"schedule_id": "mon-wed", "time": dt.time(11, 15)})
        assert [room["name"] for room in result["rooms"]] == ["Kitchen"]

    @pytest.mark.asyncio
    async def test_time_and_off_keep_its_rooms(self, hass: Any) -> None:
        robot = _rooms_robot()
        result = await csa.async_update(hass, _entry(robot), {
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
            await csa.async_update(hass, _entry(robot), {"schedule_id": "mon-wed", "days": ["sat"]})
        assert err.value.translation_key == "schedule_day_taken"
        await csa.async_update(hass, _entry(robot), {
            "schedule_id": "mon-wed", "days": ["sat"], "replace_day": True,
        })
        _key, sent = robot.sent[0]
        assert [e["start"]["day"] for e in sent] == [[6]], "Saturday's own entry is gone"

    @pytest.mark.asyncio
    async def test_replace_day_keeps_the_gap_on_a_day_already_shared(self, hass: Any) -> None:
        """4.9.2: the flag takes over the days gained; a new time beside
        the clean already there was written without a word."""
        robot = _rooms_robot()
        entry = _entry(robot)
        await csa.async_update(hass, entry, {
            "schedule_id": "sat", "days": ["sat", "mon"], "time": dt.time(14, 0),
            "allow_same_day": True,
        })
        written = len(robot.sent)
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_update(hass, entry, {
                "schedule_id": "mon-sat", "time": dt.time(10, 0), "replace_day": True})
        assert err.value.translation_key == "schedule_too_close"
        assert len(robot.sent) == written
        # Far enough, and a call that leaves the time alone, go through.
        await csa.async_update(hass, entry, {
            "schedule_id": "mon-sat", "time": dt.time(15, 0), "replace_day": True})
        await csa.async_update(hass, entry, {
            "schedule_id": "mon-sat", "time": dt.time(15, 0), "enabled": False, "replace_day": True})
        assert [e["start"]["day"] for e in robot.sent[-1][1]] == [[1, 3], [1, 6]]

    @pytest.mark.asyncio
    async def test_replace_day_takes_a_day_over_at_any_time(self, hass: Any) -> None:
        """The clean it is too close to is the one it replaces."""
        robot = _rooms_robot()
        await csa.async_update(hass, _entry(robot), {
            "schedule_id": "sat", "days": ["sat", "mon"], "time": dt.time(8, 0),
            "replace_day": True})
        assert [e["start"]["day"] for e in robot.sent[-1][1]] == [[3], [1, 6]]

    @pytest.mark.asyncio
    async def test_replace_day_without_a_new_time_asks_for_no_gap(self, hass: Any) -> None:
        """Two cleans an hour apart, made elsewhere: one can be switched off."""
        robot = _rooms_robot()
        entries = robot.master_state["state"]["reported"]["cleanSchedule2"]
        entries[1]["start"] = {"day": [1, 6], "hour": 10, "min": 0}
        await csa.async_update(hass, _entry(robot), {
            "schedule_id": "mon-sat", "enabled": False, "replace_day": True})
        assert robot.sent[-1][1][1]["enabled"] is False

    @pytest.mark.asyncio
    async def test_allow_same_day_adds_a_day_beside_another_entry(self, hass: Any) -> None:
        """With the flag, a schedule can gain a day another holds, when
        its time is far enough from that day's other clean."""
        robot = _rooms_robot()
        result = await csa.async_update(hass, _entry(robot), {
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
            await csa.async_update(hass, _entry(robot), {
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
            await csa.async_update(hass, _entry(robot), {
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
        await csa.async_update(hass, _entry(robot), {"schedule_id": "mon-tue~2", **change})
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
        result = await csa.async_update(hass, _entry(robot), {
            "schedule_id": "mon~2", "time": dt.time(13, 0), "allow_same_day": True,
        })
        _key, sent = robot.sent[0]
        assert [(e["start"]["day"], e["start"]["hour"]) for e in sent] == [([1], 9), ([1], 13)]
        assert result["confirmed"]

    @pytest.mark.asyncio
    async def test_legacy_moves_a_day(self, hass: Any) -> None:
        robot = _legacy_robot()
        result = await csa.async_update(hass, _entry(robot), {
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
        result = await csa.async_update(hass, _entry(robot), {"schedule_id": "fri", "time": dt.time(9, 30)})
        assert (result["id"], result["time"]) == ("fri", "09:30")
        assert await csa.async_delete(hass, _entry(robot), {"schedule_id": "mon"}) == {"deleted": "mon"}

    @pytest.mark.asyncio
    async def test_legacy_refuses_a_day_another_holds(self, hass: Any) -> None:
        robot = _legacy_robot()
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_update(hass, _entry(robot), {"schedule_id": "mon", "days": ["wed"]})
        assert err.value.translation_placeholders == {"days": "wed"}

    @pytest.mark.asyncio
    async def test_an_unknown_or_missing_id(self, hass: Any) -> None:
        robot = _rooms_robot()
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_update(hass, _entry(robot), {"schedule_id": "sun"})
        assert err.value.translation_key == "schedule_id_gone"
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_update(hass, _entry(robot), {})
        assert err.value.translation_key == "schedule_id_required"


class TestDelete:

    @pytest.mark.asyncio
    async def test_the_entry_goes(self, hass: Any) -> None:
        robot = _rooms_robot()
        assert await csa.async_delete(hass, _entry(robot), {"schedule_id": "sat"}) == {"deleted": "sat"}
        _key, sent = robot.sent[0]
        assert [e["start"]["day"] for e in sent] == [[1, 3]]

    @pytest.mark.asyncio
    async def test_a_legacy_day_holds_no_cleaning_any_more(self, hass: Any) -> None:
        robot = _legacy_robot()
        await csa.async_delete(hass, _entry(robot), {"schedule_id": "wed"})
        _key, sent = robot.sent[0]
        assert sent["cycle"] == ["none", "start", "none", "none", "none", "none", "none"]
        assert sent["h"][3] == 9, "the time is kept for later"


class _FakeBackend:
    """A room-cleaning backend that resolves room names and hands the
    region command back instead of sending it (clean_rooms build_only),
    standing in for the one the clean_room action drives."""

    def __init__(
        self, available: dict[str, str], *,
        bare_map: str | None = "map1", zones: dict[str, str] | None = None,
        cmd: dict[str, Any] | None = None, echo: bool = False,
    ) -> None:
        self._available = available
        self.bare_map = bare_map
        self._zones = zones or {}
        # `echo`: build one region per resolved room, as classic_region_start
        # would, so the whole _update flow (and the carry of a kept room's
        # stored params) can be checked here, where the fake robot captures
        # the write. Off by default: a canned single-region command.
        self._echo = echo
        self._cmd = cmd if cmd is not None else {
            "ordered": 1, "pmap_id": "map1",
            "regions": [{
                "region_id": "12", "type": "rid",
                "params": {"noAutoPasses": False, "twoPass": False},
            }],
            "user_pmapv_id": "v1",
        }
        self.calls: list[dict[str, Any]] = []

    async def available_rooms(self) -> dict[str, str]:
        return dict(self._available)

    async def zones_by_name(self) -> dict[str, str]:
        return dict(self._zones)

    def _built(
        self, room_ids: list[str], two_pass: Any, careful: Any,
    ) -> dict[str, Any]:
        care_key = csa.commands.CAREFUL_PARAM_KEY
        regions = []
        for index, rid in enumerate(room_ids):
            params: dict[str, Any] = {"noAutoPasses": False, "twoPass": False}
            tp = two_pass[index] if isinstance(two_pass, list) else None
            if tp is not None:
                params["twoPass"] = bool(tp)
            cf = careful[index] if isinstance(careful, list) else None
            if cf is not None and care_key:
                params[care_key] = 1 if cf else 0
            regions.append({
                "region_id": rid.rsplit("/", 1)[-1], "type": "rid", "params": params,
            })
        return {
            "ordered": 1, "pmap_id": self.bare_map, "regions": regions,
            "user_pmapv_id": "v1",
        }

    async def clean_rooms(
        self, room_ids: list[str], *, ordered: bool = True,
        two_pass: Any = None, careful: Any = None, build_only: bool = False,
        **_kw: Any,
    ) -> dict[str, Any]:
        self.calls.append({
            "room_ids": list(room_ids), "ordered": ordered,
            "two_pass": two_pass, "careful": careful, "build_only": build_only,
        })
        assert build_only, "the schedule writer builds the command, never sends it"
        if self._echo:
            return self._built(room_ids, two_pass, careful)
        return self._cmd


def _use_backend(monkeypatch: pytest.MonkeyPatch, backend: Any) -> None:
    monkeypatch.setattr(
        "custom_components.roomba_plus.room_cleaning.async_get_room_cleaning_backend",
        lambda config_entry, hass=None: backend,
    )


class TestRoomSchedules:
    """Rooms on the modern `cleanSchedule2` format: a room-targeted clean
    whose region command is built through the clean_room path."""

    def test_room_options_align_by_resolved_id_in_order(self) -> None:
        ids = ["map1/12", "map1/7", "map1/3"]
        lookup = {"Kitchen": "map1/12", "Hall": "map1/7", "Den": "map1/3"}
        by_id = csa._resolve_options(
            ids, lookup, "map1",
            [{"name": "Hall", "two_pass": True}, {"name": "Kitchen", "careful": True}],
        )
        two_pass, careful = csa._room_options(by_id, ids)
        assert two_pass == [None, True, None]
        assert careful == [True, None, None]

    def test_room_options_are_none_when_unset(self) -> None:
        ids, lookup = ["map1/12"], {"Kitchen": "map1/12"}
        assert csa._room_options(csa._resolve_options(ids, lookup, "map1", None), ids) == (None, None)
        assert csa._room_options(csa._resolve_options(ids, lookup, "map1", []), ids) == (None, None)

    def test_resolve_options_refuse_an_option_for_a_room_not_scheduled(self) -> None:
        # Review S1: an option naming a room the schedule does not clean is a
        # mistake, not something to drop in silence.
        ids, lookup = ["map1/12"], {"Kitchen": "map1/12", "Hall": "map1/7"}
        with pytest.raises(ServiceValidationError) as err:
            csa._resolve_options(
                ids, lookup, "map1", [{"name": "Hall", "two_pass": True}],
            )
        assert err.value.translation_key == "schedule_room_passes_unknown_room"
        assert err.value.translation_placeholders == {"room": "Hall"}

    def test_carry_keeps_whole_params_and_overlays_named_options(self) -> None:
        # Review U2.2: Kitchen (rid 12) stays with its stored one-pass,
        # operatingMode and Careful Drive; the call renames only its passes,
        # so noAutoPasses/twoPass take the new build and the rest is kept.
        # Hall (rid 7) is new, so it keeps what was just built.
        cmd = {"pmap_id": "map1", "regions": [
            {"region_id": "12", "type": "rid",
             "params": {"noAutoPasses": True, "twoPass": True}},
            {"region_id": "7", "type": "rid",
             "params": {"noAutoPasses": False, "twoPass": False}},
        ]}
        inherit = {("rid", "12"): {
            "noAutoPasses": True, "twoPass": False, "operatingMode": 2, "gentleMode": 1,
        }}
        by_id = {"map1/12": {"name": "Kitchen", "two_pass": True}}
        csa._carry_stored_params(cmd, ["map1/12", "map1/7"], by_id, inherit, "map1")
        kitchen = cmd["regions"][0]["params"]
        assert kitchen["operatingMode"] == 2 and kitchen["gentleMode"] == 1  # kept
        assert kitchen["noAutoPasses"] is True and kitchen["twoPass"] is True  # new passes
        assert cmd["regions"][1]["params"] == {"noAutoPasses": False, "twoPass": False}

    def test_carry_skips_when_the_map_changed(self) -> None:
        # Review U2.2: stored settings belong to the old map, not this room.
        cmd = {"pmap_id": "map2", "regions": [
            {"region_id": "12", "type": "rid", "params": {"twoPass": True}}]}
        inherit = {("rid", "12"): {"twoPass": False, "operatingMode": 2}}
        csa._carry_stored_params(cmd, ["map2/12"], {}, inherit, "map1")
        assert cmd["regions"][0]["params"] == {"twoPass": True}

    def test_carry_matches_type_and_id_not_the_bare_number(self) -> None:
        # Review U2.2: a zone 2 must not pass its settings to room 2.
        cmd = {"pmap_id": "map1", "regions": [
            {"region_id": "2", "type": "rid", "params": {"twoPass": False}}]}
        inherit = {("zid", "2"): {"twoPass": True, "operatingMode": 9}}
        csa._carry_stored_params(cmd, ["map1/2"], {}, inherit, "map1")
        assert cmd["regions"][0]["params"] == {"twoPass": False}

    @pytest.mark.asyncio
    async def test_create_with_rooms_stores_the_region_command(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = _FakeBackend({"Kitchen": "map1/12"})
        _use_backend(monkeypatch, backend)
        robot = _rooms_robot()
        await csa.async_create(hass, _entry(robot), {
            "days": ["fri"], "time": dt.time(7, 0), "rooms": ["Kitchen"],
        })
        _key, sent = robot.sent[0]
        assert sent[-1]["cmd"] == {"command": "start", **backend._cmd}
        assert backend.calls[0]["room_ids"] == ["map1/12"]
        assert backend.calls[0]["ordered"] is True
        assert backend.calls[0]["build_only"] is True

    @pytest.mark.asyncio
    async def test_per_room_two_pass_reaches_the_backend(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = _FakeBackend({"Kitchen": "map1/12", "Hall": "map1/7"})
        _use_backend(monkeypatch, backend)
        robot = _rooms_robot()
        await csa.async_create(hass, _entry(robot), {
            "days": ["fri"], "time": dt.time(7, 0),
            "rooms": ["Kitchen", "Hall"],
            "room_passes": [{"name": "Kitchen", "two_pass": True}],
        })
        assert backend.calls[0]["room_ids"] == ["map1/12", "map1/7"]
        assert backend.calls[0]["two_pass"] == [True, None]

    @pytest.mark.asyncio
    async def test_room_passes_without_rooms_is_refused(self, hass: Any) -> None:
        robot = _rooms_robot()
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_create(hass, _entry(robot), {
                "days": ["fri"], "time": dt.time(7, 0),
                "room_passes": [{"name": "Kitchen", "two_pass": True}],
            })
        assert err.value.translation_key == "schedule_room_passes_without_rooms"
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_careful_is_refused_until_its_field_is_confirmed(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "custom_components.roomba_plus.commands.CAREFUL_PARAM_KEY", None,
        )
        robot = _rooms_robot()
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_create(hass, _entry(robot), {
                "days": ["fri"], "time": dt.time(7, 0), "rooms": ["Kitchen"],
                "room_passes": [{"name": "Kitchen", "careful": True}],
            })
        assert err.value.translation_key == "schedule_careful_unverified"
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_careful_reaches_the_backend_once_its_field_is_known(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "custom_components.roomba_plus.commands.CAREFUL_PARAM_KEY", "carefulDrive",
        )
        backend = _FakeBackend({"Kitchen": "map1/12"})
        _use_backend(monkeypatch, backend)
        robot = _rooms_robot()
        await csa.async_create(hass, _entry(robot), {
            "days": ["fri"], "time": dt.time(7, 0), "rooms": ["Kitchen"],
            "room_passes": [{"name": "Kitchen", "careful": True}],
        })
        assert backend.calls[0]["careful"] == [True]

    @pytest.mark.asyncio
    async def test_an_unknown_room_is_refused(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = _FakeBackend({"Kitchen": "map1/12"})
        _use_backend(monkeypatch, backend)
        robot = _rooms_robot()
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_create(hass, _entry(robot), {
                "days": ["fri"], "time": dt.time(7, 0), "rooms": ["Nope"],
            })
        assert err.value.translation_key == "schedule_unknown_rooms"
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_update_with_rooms_replaces_the_command(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = _FakeBackend({"Kitchen": "map1/12"})
        _use_backend(monkeypatch, backend)
        robot = _rooms_robot()
        await csa.async_update(hass, _entry(robot), {
            "schedule_id": "mon-wed", "rooms": ["Kitchen"],
        })
        _key, sent = robot.sent[0]
        assert sent[0]["cmd"] == {"command": "start", **backend._cmd}

    @pytest.mark.asyncio
    async def test_update_without_rooms_keeps_the_existing_command(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        backend = _FakeBackend({"Kitchen": "map1/12"})
        _use_backend(monkeypatch, backend)
        robot = _rooms_robot()
        await csa.async_update(hass, _entry(robot), {
            "schedule_id": "mon-wed", "time": dt.time(11, 0),
        })
        _key, sent = robot.sent[0]
        assert sent[0]["cmd"]["regions"] == [{"region_id": "12", "type": "rid"}]
        assert backend.calls == [], "no rooms named, the backend is not consulted"

    @pytest.mark.asyncio
    async def test_options_match_the_resolved_room_not_the_typed_name(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Review S1: a duplicate name is resolved and deduplicated, so an
        option lands on the room it names, never on the one left in its
        place. `[Kitchen, kitchen, Hall, Bath]` with an option for Hall put
        it on Bath while the options were aligned to the typed names."""
        backend = _FakeBackend(
            {"Kitchen": "map1/12", "Hall": "map1/7", "Bath": "map1/3"}
        )
        _use_backend(monkeypatch, backend)
        robot = _rooms_robot()
        await csa.async_create(hass, _entry(robot), {
            "days": ["fri"], "time": dt.time(7, 0),
            "rooms": ["Kitchen", "kitchen", "Hall", "Bath"],
            "room_passes": [{"name": "Hall", "two_pass": True}],
        })
        assert backend.calls[0]["room_ids"] == ["map1/12", "map1/7", "map1/3"]
        assert backend.calls[0]["two_pass"] == [None, True, None]

    @pytest.mark.asyncio
    async def test_an_option_for_a_room_not_in_the_schedule_is_refused(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Review S1: Hall is a real room, but this schedule does not clean
        it, so an option for it is a mistake worth reporting."""
        backend = _FakeBackend({"Kitchen": "map1/12", "Hall": "map1/7"})
        _use_backend(monkeypatch, backend)
        robot = _rooms_robot()
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_create(hass, _entry(robot), {
                "days": ["fri"], "time": dt.time(7, 0), "rooms": ["Kitchen"],
                "room_passes": [{"name": "Hall", "two_pass": True}],
            })
        assert err.value.translation_key == "schedule_room_passes_unknown_room"
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_update_keeps_the_options_of_a_room_that_stays(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Review S2/U2.2: Kitchen had one pass, operatingMode and Careful
        Drive; changing the room list to keep it and add Hall must carry its
        whole settings over, not reset it to the robot's defaults."""
        monkeypatch.setattr(
            "custom_components.roomba_plus.commands.CAREFUL_PARAM_KEY", "carefulDrive",
        )
        backend = _FakeBackend({"Kitchen": "map1/12", "Hall": "map1/7"}, echo=True)
        _use_backend(monkeypatch, backend)
        robot = _Robot({"cleanSchedule2": [
            {"enabled": True, "type": 0,
             "start": {"day": [1, 3], "hour": 9, "min": 30},
             "cmd": {"command": "start", "pmap_id": "map1", "regions": [
                 {"region_id": "12", "type": "rid",
                  "params": {"noAutoPasses": True, "twoPass": False,
                             "operatingMode": 2, "carefulDrive": 1}},
             ]}},
        ]})
        await csa.async_update(hass, _entry(robot), {
            "schedule_id": "mon-wed", "rooms": ["Kitchen", "Hall"],
        })
        _key, sent = robot.sent[0]
        regions = {r["region_id"]: r["params"] for r in sent[0]["cmd"]["regions"]}
        # Kitchen kept whole: one pass, operatingMode and Careful Drive.
        assert regions["12"] == {
            "noAutoPasses": True, "twoPass": False, "operatingMode": 2, "carefulDrive": 1,
        }
        # Hall is new, built fresh from the robot's defaults.
        assert regions["7"] == {"noAutoPasses": False, "twoPass": False}

    @pytest.mark.asyncio
    async def test_update_with_a_new_option_overrides_the_kept_one(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Review S2/U2.2: naming new passes for a kept room replaces its
        stored passes, while the rest of its stored settings stay."""
        monkeypatch.setattr(
            "custom_components.roomba_plus.commands.CAREFUL_PARAM_KEY", "carefulDrive",
        )
        backend = _FakeBackend({"Kitchen": "map1/12"}, echo=True)
        _use_backend(monkeypatch, backend)
        robot = _Robot({"cleanSchedule2": [
            {"enabled": True, "type": 0,
             "start": {"day": [1, 3], "hour": 9, "min": 30},
             "cmd": {"command": "start", "pmap_id": "map1", "regions": [
                 {"region_id": "12", "type": "rid",
                  "params": {"noAutoPasses": True, "twoPass": True,
                             "operatingMode": 2, "carefulDrive": 1}},
             ]}},
        ]})
        await csa.async_update(hass, _entry(robot), {
            "schedule_id": "mon-wed", "rooms": ["Kitchen"],
            "room_passes": [{"name": "Kitchen", "two_pass": False}],
        })
        _key, sent = robot.sent[0]
        params = sent[0]["cmd"]["regions"][0]["params"]
        # New passes applied; operatingMode and Careful Drive kept.
        assert params["twoPass"] is False
        assert params["operatingMode"] == 2 and params["carefulDrive"] == 1

    @pytest.mark.asyncio
    async def test_update_with_empty_rooms_returns_to_whole_home(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Review S3/U2.1: `rooms: []` is a named, empty list -- it clears
        the schedule's rooms back to a whole-home clean, written as a plain
        `{"command": "start"}` (the firmware refuses an entry with neither
        `cmd` nor `cmdStr`), not a dropped command."""
        backend = _FakeBackend({"Kitchen": "map1/12"})
        _use_backend(monkeypatch, backend)
        robot = _rooms_robot()
        await csa.async_update(hass, _entry(robot), {
            "schedule_id": "mon-wed", "rooms": [],
        })
        _key, sent = robot.sent[0]
        assert sent[0]["cmd"] == {"command": "start"}, "a plain whole-home start"
        assert backend.calls == [], "no rooms to build, the backend is not consulted"

    @pytest.mark.asyncio
    async def test_update_reads_and_replaces_a_cmdstr_command(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Review U2.3: an entry that keeps its command as `cmdStr` text (an
        S9+) is read for its stored settings through schedule2_command, and
        the new command replaces the text rather than sitting beside it."""
        monkeypatch.setattr(
            "custom_components.roomba_plus.commands.CAREFUL_PARAM_KEY", "carefulDrive",
        )
        backend = _FakeBackend({"Kitchen": "map1/12", "Hall": "map1/7"}, echo=True)
        _use_backend(monkeypatch, backend)
        cmd_text = (
            "{'command': 'start', 'pmap_id': 'map1', 'regions': "
            "[{'region_id': '12', 'type': 'rid', 'params': "
            "{'noAutoPasses': true, 'twoPass': false, 'operatingMode': 2}}]}"
        )
        robot = _Robot({"cleanSchedule2": [
            {"enabled": True, "type": 0,
             "start": {"day": [1, 3], "hour": 9, "min": 30}, "cmdStr": cmd_text},
        ]})
        await csa.async_update(hass, _entry(robot), {
            "schedule_id": "mon-wed", "rooms": ["Kitchen", "Hall"],
        })
        _key, sent = robot.sent[0]
        entry = sent[0]
        assert "cmdStr" not in entry, "the stale cmdStr text is cleared"
        regions = {r["region_id"]: r["params"] for r in entry["cmd"]["regions"]}
        assert regions["12"] == {
            "noAutoPasses": True, "twoPass": False, "operatingMode": 2,
        }, "Kitchen's stored cmdStr settings were carried over"
        assert regions["7"] == {"noAutoPasses": False, "twoPass": False}

    @pytest.mark.asyncio
    async def test_update_empty_rooms_clears_a_cmdstr_command(
        self, hass: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Review U2.1/U2.3: `rooms: []` on a `cmdStr` entry writes a plain
        start and drops the text, so the old rooms do not linger."""
        backend = _FakeBackend({"Kitchen": "map1/12"})
        _use_backend(monkeypatch, backend)
        cmd_text = (
            "{'command': 'start', 'pmap_id': 'map1', 'regions': "
            "[{'region_id': '12', 'type': 'rid', 'params': {'twoPass': true}}]}"
        )
        robot = _Robot({"cleanSchedule2": [
            {"enabled": True, "type": 0,
             "start": {"day": [1, 3], "hour": 9, "min": 30}, "cmdStr": cmd_text},
        ]})
        await csa.async_update(hass, _entry(robot), {
            "schedule_id": "mon-wed", "rooms": [],
        })
        _key, sent = robot.sent[0]
        assert sent[0]["cmd"] == {"command": "start"}
        assert "cmdStr" not in sent[0]
