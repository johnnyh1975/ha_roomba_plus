"""schedule_ownership: whose a Prime schedule is (Card I30, 8.12.)."""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.roomba_plus import schedule_ownership as so
from tests.test_schedules import _prime


class TestScheduleOwner:
    """Card I30: one rule for whose a Prime schedule is."""

    @staticmethod
    def _owners(blid: str | None, *schedules: Any) -> list[str | None]:
        owner = so.schedule_owner(schedules, blid)
        return [owner(s) for s in schedules]

    def test_the_robot_s_id_makes_the_ids_compare(self) -> None:
        mine, shared, other = _prime("S1", robot_id="0123456789ABCDEF"), _prime("S2"), _prime("S3", robot_id="ABCDEF1234567890")
        assert self._owners("0123456789abcdef", mine, shared, other) == ["own", "household", "other"]

    def test_two_other_robots_compare_too(self) -> None:
        one, two, shared = _prime("S1", robot_id="ABCDEF1234567890"), _prime("S2", robot_id="FEDCBA9876543210"), _prime("S3")
        assert self._owners("0123456789ABCDEF", one, two, shared) == ["other", "other", "household"]

    @pytest.mark.parametrize("ids", [["ABCDEF1234567890", None], [None, None]])
    def test_one_foreign_id_or_none_is_unknown(self, ids: list[str | None]) -> None:
        schedules = [_prime(f"S{i}", robot_id=rid) if rid else _prime(f"S{i}") for i, rid in enumerate(ids)]
        assert self._owners("0123456789ABCDEF", *schedules) == [None, None]

    def test_a_deleted_schedule_is_no_evidence(self) -> None:
        """It may name a robot that left the household: with it, this
        robot's own schedules under another id would read as another's."""
        kept, gone = _prime("S1", robot_id="ABCDEF1234567890"), _prime("S2", robot_id="FEDCBA9876543210", deleted=True)
        assert self._owners("0123456789ABCDEF", kept, gone) == [None, None]

    def test_quiet_hours_are_evidence(self) -> None:
        quiet = _prime("Q", robot_id="0123456789ABCDEF", end={"day": [1], "hour": 7, "min": 0})
        other = _prime("S1", robot_id="ABCDEF1234567890")
        assert self._owners("0123456789ABCDEF", quiet, other)[1] == "other"



class TestOfAnotherRobot:
    """Decided 8.12.: another robot's schedule leaves this robot's
    switches, calendar and next clean -- only where provably another's."""

    def test_only_with_this_robot_s_own_id_among_them(self) -> None:
        mine, shared, other = (_prime("S1", robot_id="0123456789ABCDEF"), _prime("S2"),
                               _prime("S3", robot_id="ABCDEF1234567890"))
        assert so.this_robots([mine, shared, other], "0123456789abcdef") == [mine, shared]

    def test_two_other_ids_are_not_proof(self) -> None:
        """This robot may be one of them under an id that reads
        differently (Card I31): nothing is left out."""
        one, two = _prime("S1", robot_id="ABCDEF1234567890"), _prime("S2", robot_id="FEDCBA9876543210")
        assert so.this_robots([one, two], "0123456789ABCDEF") == [one, two]

    def test_a_deleted_schedule_is_no_proof(self) -> None:
        gone = _prime("S1", robot_id="0123456789ABCDEF", deleted=True)
        other = _prime("S2", robot_id="ABCDEF1234567890")
        assert so.of_another_robot([gone, other], "0123456789ABCDEF")(other) is False
