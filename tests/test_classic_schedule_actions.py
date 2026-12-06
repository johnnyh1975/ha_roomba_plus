"""The schedule actions on a Classic robot (4.9.0, Card I28, I29)."""

from __future__ import annotations

import copy
import datetime as dt
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.exceptions import ServiceValidationError

from custom_components.roomba_plus import classic_schedule_actions as csa


class _Robot:
    """A Classic robot that stores what it is sent and reports it back,
    as `store` makes of it."""

    def __init__(self, reported: dict[str, Any], store: Any = None, *, answers: bool = True) -> None:
        self.master_state = {"state": {"reported": reported}}
        self.sent: list[tuple[str, Any]] = []
        self.store = store
        self.answers = answers

    async def set_preference(self, key: str, value: Any) -> None:
        self.sent.append((key, copy.deepcopy(value)))
        if self.answers:
            stored = self.store(value) if self.store else value
            self.master_state["state"]["reported"][key] = copy.deepcopy(stored)


def _entry(robot: _Robot) -> Any:
    return SimpleNamespace(runtime_data=SimpleNamespace(roomba=robot, prime_robot=None))


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(csa, "CONFIRM_S", 0.05)
    monkeypatch.setattr(csa, "_POLL_S", 0.01)


LEGACY = {
    "cycle": ["none", "start", "none", "start", "none", "none", "none"],
    "h": [0, 9, 0, 9, 0, 0, 0],
    "m": [0, 30, 0, 30, 0, 0, 0],
}


def _rooms_robot(**kwargs: Any) -> _Robot:
    return _Robot({"cleanSchedule2": [
        {"enabled": True, "type": 0, "start": {"day": [1, 3], "hour": 9, "min": 30},
         "cmd": {"command": "start", "pmap_id": "map1", "regions": [{"region_id": "12", "type": "rid"}]}},
        {"enabled": True, "type": 0, "start": {"day": [6], "hour": 10, "min": 0},
         "cmd": {"command": "start"}},
    ]}, **kwargs)


class TestCreate:

    @pytest.mark.asyncio
    async def test_legacy_sets_each_day(self, hass: Any) -> None:
        robot = _Robot({"cleanSchedule": copy.deepcopy(LEGACY)})
        result = await csa.async_create(hass, _entry(robot), {
            "days": ["fri", "sat"], "time": dt.time(7, 0),
        })
        key, sent = robot.sent[0]
        assert key == "cleanSchedule"
        assert sent["cycle"] == ["none", "start", "none", "start", "none", "start", "start"]
        assert (sent["h"][5], sent["m"][6]) == (7, 0)
        assert (result["id"], result["confirmed"]) == ("fri-sat", True)

    @pytest.mark.asyncio
    async def test_a_day_that_is_taken_is_refused(self, hass: Any) -> None:
        """Card I28: the card never replaces a schedule silently."""
        robot = _Robot({"cleanSchedule": copy.deepcopy(LEGACY)})
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_create(hass, _entry(robot), {"days": ["mon"], "time": dt.time(7, 0)})
        assert err.value.translation_key == "schedule_day_taken"
        assert err.value.translation_placeholders == {"days": "mon"}
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_replace_day_takes_it_over(self, hass: Any) -> None:
        robot = _Robot({"cleanSchedule": copy.deepcopy(LEGACY)})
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
        await csa.async_create(hass, _entry(robot), {
            "days": ["wed"], "time": dt.time(8, 0), "replace_day": True,
        })
        _key, sent = robot.sent[0]
        assert sent[0]["start"]["day"] == [1], "Wednesday left the Monday entry"
        assert sent[0]["cmd"]["regions"], "its rooms stay"

    @pytest.mark.asyncio
    async def test_the_robot_holds_21_entries_at_most(self, hass: Any) -> None:
        full = [{"enabled": True, "start": {"day": [1], "hour": h, "min": 0}} for h in range(21)]
        robot = _Robot({"cleanSchedule2": full})
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_create(hass, _entry(robot), {"days": ["sun"], "time": dt.time(23, 0)})
        assert err.value.translation_key == "schedule_change_rejected"

    @pytest.mark.parametrize(("field", "value"), [
        ("frequency", "MONTHLY"), ("rooms", ["map1/12"]), ("name", "Morning"), ("pad_wetness", 2),
    ])
    @pytest.mark.asyncio
    async def test_what_the_format_cannot_hold_is_refused(self, hass: Any, field: str, value: Any) -> None:
        robot = _rooms_robot()
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_create(hass, _entry(robot), {
                "days": ["tue"], "time": dt.time(8, 0), field: value,
            })
        assert err.value.translation_key == "schedule_field_unsupported"
        assert err.value.translation_placeholders == {"field": field}
        assert robot.sent == []

    @pytest.mark.asyncio
    async def test_a_legacy_day_cannot_be_off(self, hass: Any) -> None:
        robot = _Robot({"cleanSchedule": copy.deepcopy(LEGACY)})
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_create(hass, _entry(robot), {
                "days": ["tue"], "time": dt.time(8, 0), "enabled": False,
            })
        assert err.value.translation_placeholders == {"field": "enabled"}

    @pytest.mark.asyncio
    async def test_no_schedule_no_connection(self, hass: Any) -> None:
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_create(hass, _entry(_Robot({})), {"days": ["tue"], "time": dt.time(8, 0)})
        assert err.value.translation_key == "no_robot_schedule"
        entry = SimpleNamespace(runtime_data=SimpleNamespace(roomba=None))
        with pytest.raises(ServiceValidationError):
            await csa.async_create(hass, entry, {"days": ["tue"], "time": dt.time(8, 0)})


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
    async def test_a_robot_that_drops_the_entry(self, hass: Any) -> None:
        robot = _rooms_robot(store=lambda value: value[:-1])
        result = await csa.async_create(hass, _entry(robot), {"days": ["tue"], "time": dt.time(8, 0)})
        assert (result["id"], result["time"], result["confirmed"]) == ("tue", "08:00", False)

    @pytest.mark.asyncio
    async def test_a_robot_that_does_not_report_back(self, hass: Any) -> None:
        robot = _rooms_robot(answers=False)
        result = await csa.async_create(hass, _entry(robot), {"days": ["tue"], "time": dt.time(8, 0)})
        assert (result["id"], result["confirmed"]) == ("tue", False)

    @pytest.mark.asyncio
    async def test_a_legacy_robot_groups_the_day_with_its_time(self, hass: Any) -> None:
        robot = _Robot({"cleanSchedule": copy.deepcopy(LEGACY)})
        result = await csa.async_create(hass, _entry(robot), {"days": ["fri"], "time": dt.time(9, 30)})
        assert (result["id"], result["confirmed"]) == ("mon-wed-fri", True)


class TestUpdate:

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
    async def test_legacy_moves_the_days(self, hass: Any) -> None:
        robot = _Robot({"cleanSchedule": copy.deepcopy(LEGACY)})
        result = await csa.async_update(hass, _entry(robot), {
            "schedule_id": "mon-wed", "days": ["tue", "wed"], "time": dt.time(8, 0),
        })
        _key, sent = robot.sent[0]
        assert sent["cycle"] == ["none", "none", "start", "start", "none", "none", "none"]
        assert (sent["h"][2], sent["h"][3]) == (8, 8)
        assert result["id"] == "tue-wed"

    @pytest.mark.asyncio
    async def test_legacy_keeps_its_days_when_only_the_time_changes(self, hass: Any) -> None:
        robot = _Robot({"cleanSchedule": copy.deepcopy(LEGACY)})
        result = await csa.async_update(hass, _entry(robot), {"schedule_id": "mon-wed", "time": dt.time(6, 0)})
        assert (result["id"], result["time"]) == ("mon-wed", "06:00")

    @pytest.mark.asyncio
    async def test_legacy_refuses_a_day_another_time_holds(self, hass: Any) -> None:
        schedule = copy.deepcopy(LEGACY)
        schedule["cycle"][5], schedule["h"][5] = "start", 7
        robot = _Robot({"cleanSchedule": schedule})
        with pytest.raises(ServiceValidationError) as err:
            await csa.async_update(hass, _entry(robot), {"schedule_id": "mon-wed", "days": ["fri"]})
        assert err.value.translation_placeholders == {"days": "fri"}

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
    async def test_legacy_days_hold_no_cleaning_any_more(self, hass: Any) -> None:
        robot = _Robot({"cleanSchedule": copy.deepcopy(LEGACY)})
        await csa.async_delete(hass, _entry(robot), {"schedule_id": "mon-wed"})
        _key, sent = robot.sent[0]
        assert sent["cycle"] == ["none"] * 7
        assert sent["h"][1] == 9, "the time is kept for later"
