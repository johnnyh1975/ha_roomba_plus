"""How much battery a mission used (4.6.0, B12)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from custom_components.roomba_plus import mission_battery as mb
from tests.mission_records import record_of
from tests.runtime_data import runtime_data


def _data():
    return SimpleNamespace(mission_battery=None, prime_mission_end_figures={})


class TestStartAndEnd:
    def test_the_drop_is_the_use(self):
        data = _data()
        mb.note_start(data, 95, 12)
        mb.note_level(data, 80)
        assert mb.finish(data, 61) == {
            "battery_start_pct": 95, "battery_end_pct": 61,
            "battery_used_pct": 34, "battery_recharged": False,
        }
        assert data.mission_battery is None

    def test_a_rise_on_the_way_is_a_recharge(self):
        data = _data()
        mb.note_start(data, 40)
        mb.note_level(data, 15)
        mb.note_level(data, 70)
        fields = mb.finish(data, 60)
        assert fields["battery_used_pct"] is None
        assert fields["battery_recharged"] is True

    def test_a_recharge_the_caller_knows(self):
        data = _data()
        mb.note_start(data, 90)
        assert mb.finish(data, 50, recharged=True)["battery_used_pct"] is None

    def test_a_recharge_is_the_sum_of_its_legs(self):
        """4.9.0rc4: 44 to 15 on the way out, 63 to 58 after the charge:
        34 points, where the end level alone (44 to 58) says nothing."""
        data = _data()
        mb.note_start(data, 44)
        mb.note_dock(data, 15)
        mb.note_resume(data, 63)
        fields = mb.finish(data, 58, recharged=True)
        assert fields["battery_used_pct"] == 34
        assert fields["battery_recharged"] is True

    def test_two_recharges_add_three_legs(self):
        data = _data()
        mb.note_start(data, 80)
        mb.note_dock(data, 20)
        mb.note_resume(data, 70)
        mb.note_dock(data, 25)
        mb.note_resume(data, 50)
        assert mb.finish(data, 40, recharged=True)["battery_used_pct"] == 60 + 45 + 10

    @pytest.mark.parametrize("dock, resume", [(None, 63), (15, None)])
    def test_a_leg_not_known_is_no_figure(self, dock, resume):
        """No level carried through the charge: none rather than a part."""
        data = _data()
        mb.note_start(data, 44)
        mb.note_dock(data, dock)
        mb.note_resume(data, resume)
        assert mb.finish(data, 58, recharged=True)["battery_used_pct"] is None

    def test_no_start_no_figure(self):
        data = _data()
        mb.note_level(data, 50)
        assert mb.finish(data, 40) == {
            "battery_start_pct": None, "battery_end_pct": 40,
            "battery_used_pct": None, "battery_recharged": None,
        }

    def test_nonsense_levels_are_not_levels(self):
        data = _data()
        mb.note_start(data, True)
        assert data.mission_battery is None
        mb.note_start(data, 150)
        assert data.mission_battery is None
        mb.note_start(data, 90)
        mb.note_level(data, "x")
        assert mb.finish(data, None)["battery_used_pct"] is None

    def test_a_higher_end_without_a_seen_rise_is_no_figure(self):
        data = _data()
        mb.note_start(data, 50)
        assert mb.finish(data, 60)["battery_used_pct"] is None


class TestPerSquareMetre:
    def test_per_m2(self):
        record = record_of({"area_sqft": 215.278, "battery_used_pct": 20})
        assert mb.per_m2(record) == round(20 / (215.278 * mb.SQFT_TO_M2), 3)

    def test_without_area_or_use_none(self):
        assert mb.per_m2(record_of({"battery_used_pct": 20})) is None
        assert mb.per_m2(record_of({"area_sqft": 0, "battery_used_pct": 20})) is None
        assert mb.per_m2(record_of({"area_sqft": 100, "battery_used_pct": None})) is None

    def test_apply(self):
        record = record_of({"area_sqft": 107.639})
        mb.apply(record, {"battery_used_pct": 10})
        assert record.battery_used_pct_per_m2 == round(10 / (107.639 * mb.SQFT_TO_M2), 3)


class TestPrimeHandOver:
    def test_the_sync_takes_what_the_coordinator_kept(self):
        data = _data()
        mb.keep_prime(data, 77, {"battery_used_pct": 12, "estimated_duration_min": 30.0})
        record = record_of({"nMssn": 77})
        mb.take_prime(data, record)
        assert record.battery_used_pct == 12
        assert record.estimated_duration_min == 30.0
        assert data.prime_mission_end_figures == {}

    def test_another_mission_takes_nothing(self):
        data = _data()
        mb.keep_prime(data, 77, {"battery_used_pct": 12})
        record = {"nMssn": 78}
        mb.take_prime(data, record_of(record))
        assert "battery_used_pct" not in record

    def test_no_number_nothing_kept(self):
        data = _data()
        mb.keep_prime(data, None, {"battery_used_pct": 12})
        assert data.prime_mission_end_figures == {}
        mb.take_prime(data, record_of({}))

    def test_only_the_newest_are_kept(self):
        data = runtime_data()
        for n in range(30):
            mb.keep_prime(data, n, {"battery_used_pct": n})
        assert len(data.prime_mission_end_figures) == 20
        assert "0" not in data.prime_mission_end_figures
