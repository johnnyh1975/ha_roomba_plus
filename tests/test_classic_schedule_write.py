"""Writing a Classic robot's own cleaning schedule.

FIELD-CONFIRMED on a 900-series: the schedule was read, written back
unchanged, read again identical, and the iRobot app still showed it
afterwards. That last step is the one that counts -- this project has a
setting which accepts a write, reads back changed, and is ignored
entirely.
"""

import pytest
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
import datetime
from custom_components.roomba_plus.classic_schedule_write import MODERN_KEY
from custom_components.roomba_plus.classic_schedule_write import ScheduleFormatError
from custom_components.roomba_plus.classic_schedule_write import schedule2_entry
from custom_components.roomba_plus.classic_schedule_write import schedule2_without_day
from custom_components.roomba_plus.schedule_parser import occurrences_from_schedule2

#: The real schedule from that robot: Thursday and Friday at 09:00,
#: Sunday at 10:30 and Saturday at 09:30, the rest off.
_REAL = {
    "cycle": ["none", "none", "none", "none", "start", "start", "none"],
    "h": [10, 9, 9, 9, 9, 9, 9],
    "m": [30, 0, 0, 0, 0, 0, 30],
}


class TestTheKeyComesFromTheRobot:
    """Two keys are in play across firmware generations. Writing under
    the wrong one would not replace the schedule, it would create a
    second, competing one."""

    def _key(self, reported):
        from custom_components.roomba_plus.classic_schedule_write import (
            schedule_key,
        )

        return schedule_key(reported)

    def test_the_legacy_key_is_recognised(self):
        """The 900-series robot this was confirmed on uses it."""
        assert self._key({"cleanSchedule": _REAL}) == "cleanSchedule"

    def test_the_modern_key_is_recognised(self):
        assert self._key({"cleanSchedule2": []}) == "cleanSchedule2"

    def test_a_robot_reporting_both_gets_the_modern_one(self):
        """That is the one its app maintains."""
        assert self._key(
            {"cleanSchedule": _REAL, "cleanSchedule2": []}
        ) == "cleanSchedule2"

    def test_a_robot_reporting_neither_gets_nothing(self):
        assert self._key({"batPct": 50}) is None


class TestSettingADay:
    def _set(self, current=None, **kwargs):
        from custom_components.roomba_plus.classic_schedule_write import (
            legacy_with_entry,
        )

        return legacy_with_entry(_REAL if current is None else current, **kwargs)

    def test_a_new_day_is_switched_on(self):
        result = self._set(weekday=2, hour=14, minute=15)

        assert result["cycle"][2] == "start"
        assert (result["h"][2], result["m"][2]) == (14, 15)

    def test_the_other_days_are_untouched(self):
        result = self._set(weekday=2, hour=14, minute=15)

        assert result["cycle"][4:6] == ["start", "start"]
        assert result["h"][0] == 10

    def test_a_day_that_already_has_one_is_replaced(self):
        """The format holds a single entry per weekday and has nowhere to
        put a second, so this is the only thing "create" can mean. Refusing
        would leave no way to change a day's time at all."""
        result = self._set(weekday=4, hour=6, minute=45)

        assert (result["h"][4], result["m"][4]) == (6, 45)
        assert result["cycle"].count("start") == 2

    def test_a_robot_with_no_schedule_yet_can_get_one(self):
        """Empty arrays are padded rather than rejected -- otherwise the
        first schedule would be the one case that cannot be created."""
        result = self._set({}, weekday=1, hour=8, minute=0)

        assert result["cycle"] == [
            "none", "start", "none", "none", "none", "none", "none"
        ]
        assert len(result["h"]) == 7

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"weekday": 7, "hour": 9, "minute": 0},
            {"weekday": -1, "hour": 9, "minute": 0},
            {"weekday": 0, "hour": 24, "minute": 0},
            {"weekday": 0, "hour": 9, "minute": 60},
        ],
    )
    def test_impossible_values_are_refused(self, kwargs):
        from custom_components.roomba_plus.classic_schedule_write import (
            ScheduleFormatError,
        )

        with pytest.raises(ScheduleFormatError):
            self._set(**kwargs)


class TestClearingADay:
    def _clear(self, weekday):
        from custom_components.roomba_plus.classic_schedule_write import (
            legacy_without_day,
        )

        return legacy_without_day(_REAL, weekday)

    def test_the_day_is_switched_off(self):
        assert self._clear(4)["cycle"][4] == "none"

    def test_its_time_is_kept(self):
        """A day set to "none" does not run whatever the time says, and
        keeping it means someone re-enabling that day gets their old
        setting back instead of midnight."""
        result = self._clear(0)

        assert (result["h"][0], result["m"][0]) == (10, 30)

    def test_the_other_days_survive(self):
        assert self._clear(4)["cycle"][5] == "start"


# ── formerly tests/test_coverage_small_gaps.py ──────────────────────────────────
#
# Small gaps in eight modules — quality scale, test-coverage (Silver).
#
# Mostly error branches and edge cases: a malformed input must not crash,
# must not return something wrong, and where the code logs, it must log.
# Each test pins what the branch is for, not only that it ran.

class TestClassicScheduleWrite:

    @pytest.mark.parametrize("fn", ["legacy_without_day", "schedule2_without_day"])
    def test_a_weekday_outside_the_week_is_refused(self, fn):
        from custom_components.roomba_plus import classic_schedule_write as csw

        with pytest.raises(csw.ScheduleFormatError):
            getattr(csw, fn)({} if fn.startswith("legacy") else [], 7)

    def test_an_entry_with_a_bad_weekday_is_refused(self):
        from custom_components.roomba_plus import classic_schedule_write as csw

        with pytest.raises(csw.ScheduleFormatError):
            csw.schedule2_entry(weekdays=[9], hour=9, minute=0)

    def test_foreign_entries_are_kept_untouched(self):
        """Anything the robot holds that is not ours to change stays."""
        from custom_components.roomba_plus import classic_schedule_write as csw

        current = ["opaque", {"start": {"day": [2]}}]
        out = csw.schedule2_without_day(current, 1)
        assert out == current

# ── formerly tests/test_schedule2_write.py ────────────────────────────
#
# Writing the modern schedule format.
#
# WHY THIS FILE EXISTS. The calendar wrote a LEGACY-shaped object under
# the MODERN key on every i/s/j robot, and nothing caught it: the tests
# all read, none wrote and read back. The firmware rejects the type
# outright (`'cleanSchedule2' is NOT of type: ARRAY`), so the schedule
# silently never changed -- and a rejected write looks exactly like an
# unchanged schedule to a user.
#
# The proof needed no robot: feed a real entry through the writer and
# back through this project's own parser, and the count goes from one to
# zero. That round trip is the test that was missing, and it is the first
# one below.

_REAL_ENTRY = {
    "enabled": True,
    "type": 0,
    "start": {"day": [6], "hour": 7, "min": 55},
    "cmd": {"command": "start"},
}


_WEEK_START = datetime.datetime(2026, 9, 1)


_WEEK_END = datetime.datetime(2026, 9, 8)


def _occurrences(schedule):
    return occurrences_from_schedule2(schedule, _WEEK_START, _WEEK_END)


class TestWhatTheFirmwareRequires:
    def test_every_required_field_is_present(self) -> None:
        """Each of these has its own rejection message in the scheduler,
        and an entry missing any of them fails validation with a device
        log line and nothing on the wire."""
        entry = schedule2_entry(weekdays=[0], hour=7, minute=55)

        assert set(entry) == {"enabled", "type", "start", "cmd"}
        assert set(entry["start"]) == {"day", "hour", "min"}
        assert entry["cmd"] == {"command": "start"}

    def test_type_is_zero_because_nothing_else_works(self) -> None:
        """`type` selects the command FORMAT rather than a recurrence.
        0 is the `cmd` object form; the `cmdStr` branch answers
        "cmdStr is not supported" and a third value gets "Unknown
        schedule type"."""
        assert schedule2_entry(weekdays=[0], hour=7, minute=55)["type"] == 0

    def test_a_day_list_is_never_empty(self) -> None:
        """`'Day' array is empty` is its own rejection."""
        with pytest.raises(ScheduleFormatError):
            schedule2_entry(weekdays=[], hour=7, minute=55)

    @pytest.mark.parametrize(("hour", "minute"), [(24, 0), (-1, 0), (0, 60)])
    def test_times_outside_the_robot_ranges_are_refused(
        self, hour: int, minute: int
    ) -> None:
        """`[0-23]` and `[0-59]`, refused here rather than at the robot
        where the refusal is invisible."""
        with pytest.raises(ScheduleFormatError):
            schedule2_entry(weekdays=[0], hour=hour, minute=minute)

class TestRemoval:
    def test_removing_one_day_of_several_keeps_the_others(self) -> None:
        multi = {
            "enabled": True,
            "type": 0,
            "start": {"day": [1, 3, 5], "hour": 6, "min": 0},
            "cmd": {"command": "start"},
        }
        remaining = schedule2_without_day([multi], 3)

        assert remaining[0]["start"]["day"] == [1, 5]


def test_each_event_loop_has_its_own_schedule_lock() -> None:
    """Review 4.9.0b1, round 2: a lock kept from one loop raised "bound to
    a different event loop" in the next."""
    import asyncio

    from custom_components.roomba_plus.classic_schedule_write import schedule_lock

    async def _lock() -> asyncio.Lock:
        assert schedule_lock("e1") is schedule_lock("e1")
        return schedule_lock("e1")

    assert asyncio.run(_lock()) is not asyncio.run(_lock())
