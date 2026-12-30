"""The rooms a mission is planned to clean (room_plan.py)."""
from __future__ import annotations

import pytest


class TestTheMissionsEstimate:
    """update_room_progress: the estimate a room mission starts with, on
    @chebedewel's J7+ (rooms 7 and 8, running from 21 s, home at 1545 s).
    Where the estimate comes from is set here; that it reaches the
    mission's timer is what is played."""

    NAME = "classic_j7_clean_base_rooms_evac.json"

    async def _estimate(self, hass, monkeypatch, freezer, *, rooms, floors=(None, None),
                        mean=None, until=600.0, later_rooms=None):
        from custom_components.roomba_plus import sensor, sensor_rooms
        from tests.test_recorded_missions import _play

        calls = []

        def _rooms(entry, names):
            calls.append(list(names))
            if later_rooms is not None and len(calls) > 1:
                return list(later_rooms)
            return list(rooms)

        monkeypatch.setattr(sensor, "_compute_room_time_estimates", _rooms)
        monkeypatch.setattr(sensor_rooms, "shortest_plausible_room_seconds",
                            lambda entry, names: list(floors))
        if mean is not None:
            # As learned from earlier missions and kept with the profile.
            from custom_components.roomba_plus.robot_profile_store import RobotProfileStore
            original = RobotProfileStore.async_load

            async def _load(store, *args, **kwargs):
                result = await original(store, *args, **kwargs)
                store.mission_duration_mean = mean
                return result

            monkeypatch.setattr(RobotProfileStore, "async_load", _load)
        played = await _play(hass, monkeypatch, self.NAME, freezer=freezer, until=until)
        return played.estimate_sec, calls

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("case", "expected"), [
        ({"rooms": (600.0, None)}, 600.0),               # the rooms with an estimate
        ({"rooms": (600.0, 0.0)}, 600.0),                # 0 is no estimate
        ({"rooms": (600.0, 420.0)}, 1020.0),
        # None learned: the shortest plausible time of each room.
        ({"rooms": (None, None), "floors": (300.0, 0.0)}, 300.0),
        # Nor that: the robot's mean mission, 25 minutes.
        ({"rooms": (None, None), "mean": 25.0}, 1500.0),
        ({"rooms": (None, None)}, None),
    ], ids=["one-known", "zero", "both", "floor", "mean", "none"])
    async def test_the_estimate_at_the_start(
        self, hass, monkeypatch, freezer, enable_custom_integrations, case, expected,
    ):
        estimate, calls = await self._estimate(hass, monkeypatch, freezer, **case)
        assert calls[0] == ["Room 7", "Room 8"]
        assert estimate == expected

    @pytest.mark.asyncio
    async def test_an_estimate_that_comes_later_is_taken(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """None at the start; on the way home (1545 s) the rooms have one."""
        estimate, _ = await self._estimate(
            hass, monkeypatch, freezer, rooms=(None, None), until=1600.0,
            later_rooms=(600.0, 420.0))
        assert estimate == 1020.0
