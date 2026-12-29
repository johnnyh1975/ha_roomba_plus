"""What the entities show for real missions, from the robot's messages on.

Most tests of a sensor give it a record built for the test. When the
code that writes the record used another key, both stayed green and the
entity stayed empty (#342, #350). Here a recording or a cloud history
goes through the real setup and the state machine is read
(tests/entity_values.py).

TWO KINDS OF TEST.

- `TestWhatTheTestersSaw`, `TestWhatTheCloudHolds`: expectations from the
  testers' accounts, the robot's own counters and the cloud's figures,
  never from a run of the code.
- `TestNothingChangedUnnoticed`: every value as it is today, per
  recording (tests/fixtures/entity_values). It says nothing about right
  or wrong. A change that is meant is written with

      UPDATE_ENTITY_VALUES=1 pytest tests/test_entity_values.py

  and shows in the diff; a restructuring changes none.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests.entity_values import (
    RECORDINGS, Values, load_recording, play_on_an_account, play_to_the_end,
    values_on_an_account,
)
from tests.fake_irobot_cloud import (
    I3PLUS_BLID, FakeIRobotCloud, i3plus_cloud, idle_on_the_i3plus_map, load_fixture,
)

SNAPSHOTS = Path(__file__).parent / "fixtures" / "entity_values"
NAMES = sorted(p.stem for p in RECORDINGS.glob("*.json"))
CLASSIC = [name for name in NAMES if name.startswith("classic_")]
NO_VALUE = ("unknown", "unavailable")


def _state(values: Values, key: str) -> str:
    return str(values[f"sensor.{key}"]["state"])


# ── Expectations from the field ──────────────────────────────────────────────

#: Per recording what its tester described (`_source`, #286, #292, #314):
#: the last mission's result, and attributes of its summary.
LAST_MISSION: dict[str, tuple[str, dict[str, Any]]] = {
    "classic_600_app_no_position": (
        "completed", {"initiator": "localApp", "battery_recharged": False}),
    "classic_braava_m6_rooms_lid_opened_b4": ("stuck_and_resumed", {"error_code": 45}),
    "classic_combo_essential_ha_start_ends_low_battery": (
        "cancelled", {"ended_by": "low_battery"}),
    "classic_i7_plain_dock_recharge_bin_full": (
        "completed", {"initiator": "rmtApp", "battery_recharged": True}),
    "classic_i8_clean_base_two_recharges_bin_full": (
        "completed", {"scope": "whole_home", "battery_recharged": True}),
    "classic_j7_clean_base_recharge_evac": (
        "completed", {"cleaned_rooms": ["Room 0"], "battery_recharged": True}),
    "classic_j7_clean_base_rooms_evac": (
        "completed", {"cleaned_rooms": ["Room 7", "Room 8"], "battery_recharged": False}),
    "classic_j7_clean_base_rooms_evac_b7": (
        "completed", {"cleaned_rooms": ["Room 7", "Room 8"], "battery_recharged": False}),
    "classic_j7_clean_base_scheduled": ("completed", {"initiator": "schedule"}),
    "classic_j9_clean_base_evacs_recharge": (
        "completed", {"cleaned_rooms": ["Room 4"], "battery_recharged": True}),
    "prime_combo_416_app_padwash_mid_mission": (
        "completed", {"initiator": "rmtApp", "evacuations": 1}),
    "prime_combo_ha_padwash_evac": ("completed", {"initiator": "localApp", "evacuations": 1}),
    "prime_mini_ha_room_skipped_then_two_passes": ("completed", {"rooms_to_retry": ["4"]}),
    "prime_mini_ha_room_stopped_sent_home": ("cancelled", {"rooms_to_retry": ["4"]}),
    "prime_mini_ha_rooms_first_and_last_skipped": ("completed", {"rooms_to_retry": ["4", "8"]}),
    "prime_mini_ha_whole_home_evac": ("completed", {"initiator": "localApp"}),
}

#: Rooms cleaned one per mission, and which of them the history shows.
ROOMS_ONE_BY_ONE: dict[str, set[str]] = {
    # The fourth room is still being cleaned as the recording ends.
    "classic_braava_m6_rooms_one_by_one": {"Room 7", "Room 12", "Room 13"},
    "classic_braava_m6_rooms_lid_opened_b4": {"Room 7", "Room 10", "Room 12", "Room 13"},
    # Six rooms, room 2 not reached.
    "classic_j7_clean_base_rooms_path_blocked_recharge_b4": {
        "Room 0", "Room 1", "Room 3", "Room 4", "Room 7"},
    "classic_j7_clean_base_seven_rooms_recharge_b7": {
        "Room 0", "Room 1", "Room 2", "Room 3", "Room 4", "Room 6", "Room 7"},
}


class TestWhatTheTestersSaw:

    @pytest.mark.parametrize("name", sorted(LAST_MISSION))
    async def test_the_last_mission(
        self, name, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        _, values = await play_to_the_end(hass, monkeypatch, freezer, f"{name}.json")
        result, expected = LAST_MISSION[name]
        summary = values["sensor.last_mission_summary"]
        assert (_state(values, "last_mission_result"), summary["state"]) == (result, result)
        assert {key: summary[key] for key in expected} == expected

    @pytest.mark.parametrize("name", CLASSIC)
    async def test_the_robots_own_counters(
        self, name, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """`bbmssn` as the robot last reported it."""
        recording = load_recording(f"{name}.json")
        counters = dict(recording["initial"].get("bbmssn") or {})
        for message in recording["messages"]:
            counters.update(message["reported"].get("bbmssn") or {})
        _, values = await play_to_the_end(hass, monkeypatch, freezer, f"{name}.json")
        shown = {
            "nMssn": "total_missions", "nMssnOk": "successful_missions",
            "nMssnC": "canceled_missions", "nMssnF": "failed_missions",
        }
        assert {field: _state(values, key) for field, key in shown.items() if field in counters} \
            == {field: str(counters[field]) for field in shown if field in counters}

    @pytest.mark.parametrize("name", sorted(ROOMS_ONE_BY_ONE))
    async def test_the_rooms_it_cleaned(
        self, name, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        _, values = await play_to_the_end(hass, monkeypatch, freezer, f"{name}.json")
        assert set(values["sensor.room_cleaning_history"]["rooms"]) == ROOMS_ONE_BY_ONE[name]

    async def test_the_prime_figures_are_the_histories(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Mission 46 of the 416 in the robot's history: 15 min, 74 sqft."""
        _, values = await play_to_the_end(
            hass, monkeypatch, freezer, "prime_combo_416_app_padwash_mid_mission.json")
        assert _state(values, "last_mission_duration") == "15"
        assert float(_state(values, "last_mission_area")) == pytest.approx(74 * 0.092903, abs=0.05)

    @pytest.mark.xfail(strict=True, reason=(
        "the sensor counts `completed` only; streak and completion rate also "
        "count a mission that got stuck and finished"))
    async def test_a_mission_that_got_stuck_and_finished_counts(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Four missions, the lid opened in the fourth, resumed and done."""
        _, values = await play_to_the_end(
            hass, monkeypatch, freezer, "classic_braava_m6_rooms_lid_opened_b4.json")
        assert _state(values, "missions_last_30d") == "4"

    @pytest.mark.xfail(strict=True, reason=(
        "on Prime the progress attributes stay after the end and their "
        "minutes run on"))
    async def test_the_elapsed_minutes_end_with_the_mission(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """36 minutes by the robot's history; the recording runs on for
        two hours after it."""
        _, values = await play_to_the_end(
            hass, monkeypatch, freezer, "prime_combo_ha_padwash_evac.json")
        assert (values["sensor.mission_progress"].get("elapsed_run_min") or 0) < 40


# ── What the cloud holds ─────────────────────────────────────────────────────

def _filed(start: int, end: int, number: int, **figures: Any) -> dict[str, Any]:
    """A mission as the cloud files it: the newest record of the i3+
    capture, with this mission's times, number and figures. Its events
    go: they belong to the captured mission."""
    record: dict[str, Any] = load_fixture("irobot_missionhistory_i3plus.json")[0]
    record.pop("timeline", None)
    return {**record, "startTime": start, "timestamp": end, "nMssn": number,
            "missionId": f"mission-{number}", "durationM": (end - start) // 60, **figures}


class TestWhatTheCloudHolds:

    async def test_the_captured_history(
        self, hass, monkeypatch, freezer, enable_custom_integrations, aioclient_mock,
    ):
        """Three missions of an i3+: 78, 112 and 228 sqft in 10, 15 and
        40 minutes, no recharge, the bin emptied once."""
        cloud = i3plus_cloud()
        cloud.install(aioclient_mock)
        values = await values_on_an_account(
            hass, monkeypatch, freezer, cloud, idle_on_the_i3plus_map(), 1787563545)
        area = round((78 + 112 + 228) * 0.092903, 1)
        analytics = values["sensor.cleaning_analytics_30d"]
        assert float(analytics["state"]) == area
        assert analytics["time_h"] == round((10 + 15 + 40) / 60, 1)
        assert analytics["recharge_pct"] == 0
        assert float(_state(values, "cloud_recent_area_30d")) == area
        assert _state(values, "cloud_recent_time_30d") == "65"
        events = values["sensor.event_counts_30d"]
        assert (events["recharges"], events["evacuations"], events["dirt_events"]) == (0, 1, 0)

    async def test_a_mission_paused_until_it_was_given_up(
        self, hass, monkeypatch, freezer, enable_custom_integrations, aioclient_mock,
    ):
        """@BookCatKid's table in #343, missions 940 to 944 of a j7: 44
        minutes of cleaning and 457 sqft (#342), no recharge. The last
        was paused for 90 minutes and cleaned nothing."""
        table = [(940, 11, 11, 113), (941, 10, 10, 117), (942, 11, 11, 115),
                 (943, 12, 12, 112), (944, 0, 90, 0)]
        now = 1787563545
        cloud = i3plus_cloud()
        cloud.missions[I3PLUS_BLID] = [
            _filed(start := now - (945 - number) * 86400, start + duration * 60, number,
                   runM=run, durationM=duration, chrgM=0, sqft=sqft)
            for number, run, duration, sqft in reversed(table)
        ]
        cloud.install(aioclient_mock)
        values = await values_on_an_account(
            hass, monkeypatch, freezer, cloud, idle_on_the_i3plus_map(), now)
        analytics = values["sensor.cleaning_analytics_30d"]
        assert (float(analytics["state"]), analytics["time_h"]) == (42.5, 0.7)
        assert analytics["recharge_pct"] == 0
        assert _state(values, "cloud_recent_time_30d") == "44"

    @pytest.mark.parametrize("chrgs, dirt, evacs", [(0, 0, 0), (1, 3, 2)])
    async def test_the_counts_of_the_last_mission(
        self, chrgs, dirt, evacs, hass, monkeypatch, freezer, enable_custom_integrations,
        aioclient_mock,
    ):
        """The robot does not report them; the summary has them from the
        cloud's record, a 0 as 0 (#350)."""
        cloud = FakeIRobotCloud()
        cloud.add_classic_robot(I3PLUS_BLID, sku="j755020", name="Robbie")
        cloud.install(aioclient_mock)
        values = await play_on_an_account(
            hass, monkeypatch, freezer, "classic_j7_clean_base_rooms_evac.json", cloud,
            lambda start, end, number: _filed(
                start, end, number, chrgs=chrgs, dirt=dirt, evacs=evacs, sqft=200, runM=20),
        )
        summary = values["sensor.last_mission_summary"]
        assert summary["state"] == "completed"
        assert (summary["recharges"], summary["dirt_events"], summary["evacuations"]) \
            == (chrgs, dirt, evacs)


# ── Every value, as it is today ──────────────────────────────────────────────

def _one_line_each(values: dict[str, Any]) -> str:
    lines = [f"    {json.dumps(key)}: {json.dumps(value, ensure_ascii=False, sort_keys=True)}"
             for key, value in values.items()]
    return "{\n" + ",\n".join(lines) + "\n  }" if lines else "{}"


def _never_filled() -> list[str]:
    """Entities that have no value in any snapshot, halfway or after."""
    filled: set[str] = set()
    seen: set[str] = set()
    for path in SNAPSHOTS.glob("*_*.json"):
        snapshot = json.loads(path.read_text(encoding="utf-8"))
        for values in snapshot.values():
            for key, value in values.items():
                seen.add(key)
                if value is not None and value["state"] not in NO_VALUE:
                    filled.add(key)
    return sorted(seen - filled)


class TestNothingChangedUnnoticed:

    @pytest.mark.parametrize("name", NAMES)
    async def test_every_value(
        self, name, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        during, after = await play_to_the_end(hass, monkeypatch, freezer, f"{name}.json")
        # Halfway: only what differs from the end; None: not there yet.
        halfway = {key: during.get(key) for key in sorted({*during, *after})
                   if during.get(key) != after.get(key)}
        path = SNAPSHOTS / f"{name}.json"
        if os.environ.get("UPDATE_ENTITY_VALUES"):
            path.parent.mkdir(exist_ok=True)
            path.write_text(
                f'{{\n  "after": {_one_line_each(after)},\n'
                f'  "halfway": {_one_line_each(halfway)}\n}}\n', encoding="utf-8")
        assert {"after": after, "halfway": halfway} == json.loads(path.read_text(encoding="utf-8"))

    def test_the_entities_no_recording_fills(self):
        """The open list: an entity here is set up in every run and never
        shows a value, so nothing above would notice it is broken."""
        path = SNAPSHOTS / "unfilled.json"
        never = _never_filled()
        if os.environ.get("UPDATE_ENTITY_VALUES"):
            path.write_text(json.dumps(never, indent=2) + "\n", encoding="utf-8")
        assert never == json.loads(path.read_text(encoding="utf-8"))

    def test_no_snapshot_is_left_over(self):
        assert sorted(p.stem for p in SNAPSHOTS.glob("*_*.json")) == NAMES
