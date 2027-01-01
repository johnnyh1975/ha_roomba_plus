"""Missions as robots reported them, message by message (`tests/fixtures/recordings`),
through the real setup. What is expected comes from the tester's account and the
robot's own fields, never from a run of the code; what is decided otherwise today is
`xfail(strict=True)`. How they are played: docs/development/tests.md#recorded-missions"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from typing import Any

import pytest

from custom_components.roomba_plus.mission_result import mission_outcome, rooms_left_out
from tests.replay import PrimeReplay, Replay, shared_clock

RECORDINGS = Path(__file__).parent / "fixtures" / "recordings"


class _Played:
    """What Home Assistant saw while a recording played."""

    def __init__(self) -> None:
        self.started: list[tuple[float, str | None]] = []
        self.completed: list[tuple[float, str | None]] = []
        self.rooms: list[str | None] = []
        self.records: list[dict[str, Any]] = []
        #: The entry's MissionState once the recording has played.
        self.state_after: dict[str, Any] = {}
        #: What the entry noted of each start's command (diagnostics).
        self.start_commands: list[dict[str, Any]] = []
        #: The mission timer's plan once the recording has played.
        self.timer_after: dict[str, Any] = {}
        #: The recharge minutes the timer shows then (live during a mission).
        self.live_recharge_min: float | None = None
        #: The mission's estimated seconds on the timer then.
        self.estimate_sec: float | None = None
        #: The Prime mission archive: every history entry read.
        self.archive: list[dict[str, Any]] = []
        #: What the entry's MissionFlow announced, by event type.
        self.flow: list[str] = []
        #: The same events themselves.
        self.flow_events: list[Any] = []
        #: What the robot profile kept of the battery clock.
        self.kept_battery_clock: dict[str, Any] | None = None


async def _play(
    hass: Any, monkeypatch: pytest.MonkeyPatch, name: str,
    *, phases: dict[str, str] | None = None, freezer: Any = None,
    reload_at: float | None = None, reboot: bool = False, account: bool = True,
    away: tuple[float, float] | None = None, repeats: bool = True,
    until: float | None = None, then: tuple[dict[str, Any], ...] = (),
) -> _Played:
    """Play a recording. `phases` renames phases, `until` cuts it there, `then` adds
    messages. `freezer`: Home Assistant's timers follow the recording. `reload_at`:
    the entry is reloaded at that second, with `reboot` as after one of the host.
    `away`: nothing is heard between two seconds. `repeats`: the last mission message
    comes three more times, 30 s apart."""
    text = (RECORDINGS / name).read_text(encoding="utf-8")
    for old, new in (phases or {}).items():
        text = text.replace(f'"phase": "{old}"', f'"phase": "{new}"')
    recording = json.loads(text)
    if until is not None:
        recording["messages"] = [m for m in recording["messages"] if float(m["t"]) <= until]
    recording["messages"] += [dict(m) for m in then]
    played = _Played()
    if reload_at is not None or away is not None:
        # A restart keeps the room plan in its real store: the suite's
        # stand-in (conftest, _isolate_mission_timer_store) writes nothing.
        from homeassistant.helpers.storage import Store

        from custom_components.roomba_plus import mission_timer_store

        monkeypatch.setattr(mission_timer_store, "Store", Store)
    replay = Replay(hass, monkeypatch)
    bus = hass.bus
    bus.async_listen("roomba_plus_mission_started", lambda e: played.started.append(
        (replay.elapsed, e.data.get("initiator"))))
    bus.async_listen("roomba_plus_mission_completed", lambda e: played.completed.append(
        (replay.elapsed, e.data.get("result"))))
    bus.async_listen("roomba_plus_room_completed", lambda e: played.rooms.append(
        e.data.get("room_name")))
    # Every setup's MissionFlow -- a reload has one of its own -- heard
    # from its start: the setup reads the robot's state once more.
    from custom_components.roomba_plus.mission_flow import MissionFlow

    _load = MissionFlow.async_load

    async def _load_and_listen(flow: Any, *args: Any) -> None:
        flow.add_listener(lambda event: played.flow.append(type(event).__name__))
        flow.add_listener(played.flow_events.append)
        await _load(flow, *args)

    monkeypatch.setattr(MissionFlow, "async_load", _load_and_listen)
    entry = await replay.setup_from(recording)
    if not account:
        # As without an iRobot account: Roomba+ learns room times itself.
        entry.runtime_data.cloud_coordinator = None
    last = None
    unheard: dict[str, Any] = {}
    for message in recording["messages"]:
        if away is not None and float(message["t"]) > away[0]:
            if float(message["t"]) <= away[1]:
                unheard = {**unheard, **message["reported"]}
                if "cleanMissionStatus" in message["reported"]:
                    last = message["reported"]["cleanMissionStatus"]
                continue
            await replay.run_timers_until(away[0], freezer)
            await replay.restart_at(away[1], freezer, unheard)
            away = None
        if reload_at is not None and float(message["t"]) > reload_at:
            await replay.run_timers_until(reload_at, freezer)
            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            if reboot:
                # A reboot of the host starts the monotonic clock again.
                clock = shared_clock(hass)
                base = clock.elapsed
                clock.monotonic = lambda: 50.0 + (clock.elapsed - base)
            reload_at = None
        if freezer is not None:
            await replay.run_timers_until(float(message["t"]), freezer)
        await replay.at(float(message["t"]), message["reported"])
        if "cleanMissionStatus" in message["reported"]:
            last = message["reported"]["cleanMissionStatus"]
    end = float(recording["messages"][-1]["t"])
    if away is not None:
        # Back only after the recording's end.
        await replay.run_timers_until(away[0], freezer)
        end = max(away[1], end)
        await replay.restart_at(end, freezer, unheard)
    for repeat in (1, 2, 3):
        if freezer is not None:
            await replay.run_timers_until(end + 30 * repeat, freezer)
        if repeats:
            await replay.at(end + 30 * repeat, {"cleanMissionStatus": last})
    import dataclasses

    played.state_after = dataclasses.asdict(entry.runtime_data.mission_flow.state)
    played.start_commands = list(entry.runtime_data.mission_start_commands)
    timer = entry.runtime_data.mission_timer_store
    played.timer_after = {"mission_id": timer.mission_id, "planned_rooms": list(timer.planned_rooms),
                          "visited_rooms": list(timer.visited_rooms)} if timer else {}
    played.live_recharge_min = timer.recharge_min if timer else None
    played.estimate_sec = timer.total_estimated_sec if timer else None
    store = entry.runtime_data.mission_store
    played.records = [replace(r) for r in (store.records if store else [])]
    profile = entry.runtime_data.robot_profile_store
    played.kept_battery_clock = profile.battery_clock if profile else None
    await replay.unload()
    return played


def _one_mission(played: _Played, initiator: str, result: str) -> dict[str, Any]:
    assert [i for _t, i in played.started] == [initiator]
    assert [r for _t, r in played.completed] == [result]
    assert played.flow == ["MissionStarted", "MissionEnded"]
    (record,) = played.records
    assert record.result == result
    assert record.initiator == initiator
    return record


class TestASixHundred:
    """@tankdeer's 600-series (firmware 3.5.18): no position, no map, a
    plain dock, started from the app. It reports `initiator: ""` in the
    messages that end the mission, and no area or mission minutes."""

    @pytest.mark.asyncio
    async def test_a_run_from_the_app(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """`run` from 3 s, home at 2163 s, on the dock at 2621 s; the
        robot counts it a good mission (`nMssnOk` 249 -> 250)."""
        played = await _play(hass, monkeypatch, "classic_600_app_no_position.json", freezer=freezer)
        record = _one_mission(played, "localApp", "completed")
        assert record.duration_min == 44
        assert (record.battery_start_pct, record.battery_end_pct) == (100, 80)
        assert record.battery_recharged is False
        assert played.rooms == []

    @pytest.mark.asyncio
    async def test_a_restart_as_the_mission_ends(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """Home Assistant restarted between the robot's first end message
        (2621.1 s) and the next, which clears the start time: the mission
        is found by its number and closed as without the restart (C8)."""
        played = await _play(hass, monkeypatch, "classic_600_app_no_position.json",
                             freezer=freezer, reload_at=2621.3)
        assert [i for _t, i in played.started] == ["localApp"]
        assert [r for _t, r in played.completed] == ["completed"]
        (record,) = played.records
        assert record.duration_min == 44
        assert (record.battery_start_pct, record.battery_end_pct) == (100, 80)


class TestAComboEssential:
    """@gloopy-purple-liquid's Combo Essential (Y014020), connected
    locally: a whole floor started by a Home Assistant automation. 14 s
    in, the robot reports the mission again under a new id with
    `initiator: manual`; at 19 % it drives home (`hmMidMsn`, no
    `rechrgTm`) and on the dock closes the mission (`cycle: none`)
    instead of recharging and carrying on."""

    @pytest.mark.asyncio
    async def test_a_start_from_home_assistant_that_ends_on_a_low_battery(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        played = await _play(hass, monkeypatch, "classic_combo_essential_ha_start_ends_low_battery.json",
                             freezer=freezer)
        # One mission, started from Home Assistant: the robot's later
        # `manual` and new id are the same run.
        assert [i for _t, i in played.started] == ["localApp"]
        assert played.flow == ["MissionStarted", "MissionEnded"]
        (ended_at, _result), = played.completed
        # On the dock at 3835 s; the 30 s recheck closes it, since the
        # robot sends no second mission message for 22 minutes.
        assert 3835 < ended_at <= 3835 + 60
        (record,) = played.records
        assert record.initiator == "localApp"
        assert record.duration_min == 59
        assert (record.battery_start_pct, record.battery_end_pct) == (38, 13)
        # It went home to charge but did not carry on: no recharge, and
        # not done -- ended on its battery.
        assert record.battery_recharged is False
        assert (record.result, record.ended_by) == ("cancelled", "low_battery")
        assert [r for _t, r in played.completed] == ["cancelled"]
        assert played.rooms == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reload_at", [1500.0, 3000.0], ids=["cleaning", "on-the-way-home"])
    async def test_a_restart_finds_the_mission_by_its_later_start_time(
        self, hass, monkeypatch, freezer, enable_custom_integrations, reload_at,
    ):
        """The robot moves its start time 14 s in; after a restart the
        mission is found by the time it reports then (review, S2)."""
        played = await _play(hass, monkeypatch, "classic_combo_essential_ha_start_ends_low_battery.json",
                             freezer=freezer, reload_at=reload_at)
        assert [i for _t, i in played.started] == ["localApp"]
        (record,) = played.records
        assert (record.initiator, record.duration_min) == ("localApp", 59)
        assert record.battery_start_pct == 38
        # On its way home for the battery at 3000 s: kept across the
        # restart (review of 4.9.0b5, C6).
        assert record.ended_by == "low_battery"

    @pytest.mark.asyncio
    async def test_on_the_dock_for_its_bin_it_is_not_its_battery(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """A drive home whose bin is not reported full, then on the dock
        with `notReady: 16`, the bin's: ended there, not on its battery
        (review of 4.9.0b5, S2)."""
        on_its_way = {**self._ON_ITS_WAY, "notReady": 0}
        played = await _play(
            hass, monkeypatch, "classic_combo_essential_ha_start_ends_low_battery.json",
            freezer=freezer, until=2700.0, then=(
                {"t": 2761.0, "reported": {"cleanMissionStatus": on_its_way}},
                {"t": 2900.0, "reported": {"cleanMissionStatus": {
                    **on_its_way, "phase": "charge", "notReady": 16}}},
                {"t": 3000.0, "reported": {"cleanMissionStatus": {
                    **on_its_way, "phase": "charge", "cycle": "none"}}},
            ),
        )
        (record,) = played.records
        assert record.ended_by is None

    _ON_ITS_WAY = {"cycle": "clean", "phase": "hmMidMsn", "error": 0, "notReady": 15,
                   "mssnStrtTm": 1795971470, "operatingMode": 32, "initiator": "manual",
                   "nMssn": 450, "missionId": "mission-3"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("then", "result"), [
        ({"phase": "hmUsrDock"}, "completed"),
        ({"phase": "charge", "cycle": "none", "error": 46}, "error"),
    ], ids=["sent-home", "battery-abort"])
    async def test_ended_another_way_on_its_way_home(
        self, hass, monkeypatch, freezer, enable_custom_integrations, then, result,
    ):
        """On its way home for the battery, then sent home by the user or
        stopped by an empty battery (error 46): each its own end, not a
        low battery (review of 4.9.0b5, C6)."""
        played = await _play(
            hass, monkeypatch, "classic_combo_essential_ha_start_ends_low_battery.json",
            freezer=freezer, until=2800.0, then=(
                {"t": 2900.0, "reported": {"cleanMissionStatus": {**self._ON_ITS_WAY, **then}}},
                {"t": 3835.0, "reported": {"cleanMissionStatus": {
                    **self._ON_ITS_WAY, "phase": "charge", "cycle": "none", **then,
                    **({"phase": "charge"} if then["phase"] == "hmUsrDock" else {})}}},
            ),
        )
        (record,) = played.records
        assert record.ended_by is None
        assert record.result == result


class TestTheBatteryBetweenReports:
    """@msva17's j7+ (#286), seven rooms one per mission: the robot reports
    its level every 12 minutes. Room 0 started on a reported 42 % that had
    been 33 % for minutes and went home to recharge in the middle of the
    room; rooms 7 and 2, three to four minutes each between two reports,
    used 0 %."""

    @pytest.mark.asyncio
    async def test_the_level_is_carried_forward_from_the_last_report(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_seven_rooms_recharge_b7.json",
                             freezer=freezer)
        by_room = {r.zones[0]: r for r in played.records}
        # Its next report, 47 s after the start, said 33.
        assert by_room["Room 0"].battery_start_pct == 33
        assert by_room["Room 7"].battery_used_pct > 0
        assert by_room["Room 2"].battery_used_pct > 0


class TestARoomADayOnRc3:
    """@msva17's j7+ on 4.9.0rc3 (#286): seven rooms one per mission from
    the app, the first after a night full on the dock; room 0 recharges
    in the middle. The ids and names are the recording's placeholders."""

    @staticmethod
    async def _play_kept(hass, monkeypatch, freezer, kept):
        """As on a day after one that taught the battery clock: the
        profile store has it from before."""
        from custom_components.roomba_plus.robot_profile_store import RobotProfileStore

        _load = RobotProfileStore.async_load

        async def load(store, *args):
            await _load(store, *args)
            store.battery_clock = kept

        monkeypatch.setattr(RobotProfileStore, "async_load", load)
        return await _play(hass, monkeypatch, "classic_j7_clean_base_rooms_one_by_one_rc3.json",
                           freezer=freezer)

    @pytest.mark.asyncio
    async def test_a_command_reported_after_the_start_is_what_was_asked_for(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Mission 628 reported its start 0.07 s before its own command,
        and the record kept the room of the mission before as asked for."""
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_rooms_one_by_one_rc3.json",
                             freezer=freezer)
        second = played.records[1]
        assert second.last_cleaned_rooms == ["Room 3"]
        assert second.zones == ["Room 3"]

    @pytest.mark.asyncio
    async def test_a_clock_learned_before_carries_the_first_rooms(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Without it, Room 3 and Room 4 were measured from the reports
        of 81 and 71: 10 and 29 points, where they used about the same."""
        played = await self._play_kept(hass, monkeypatch, freezer,
                                       {"on_clock": True, "charge_per_min": 1.06})
        room_3, room_4 = played.records[1], played.records[2]
        assert room_3.battery_used_pct == pytest.approx(18, abs=2)
        assert room_4.battery_used_pct == pytest.approx(19, abs=2)
        assert played.kept_battery_clock["on_clock"] is True

    @pytest.mark.asyncio
    async def test_a_recharged_room_has_the_use_of_its_legs(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Room 0 left at 44, docked at about 15 and went out again at
        about 63 after 47 minutes on the dock; it ended at 58. The clock
        is learned during the day, from no clock kept before."""
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_rooms_one_by_one_rc3.json",
                             freezer=freezer)
        room_0 = next(r for r in played.records if r.zones == ["Room 0"])
        assert room_0.battery_recharged is True
        assert room_0.battery_used_pct == pytest.approx(33, abs=3)
        assert played.kept_battery_clock["on_clock"] is True
        assert played.kept_battery_clock["charge_per_min"] == pytest.approx(1.06, abs=0.1)


class TestHomeAssistantAwayAsTheMissionEnds:
    """A mission that ended while Home Assistant was away (C8; review of
    4.9.0b5, S1-S3). The robot sends its whole state when it connects;
    on its dock it may then send nothing for hours."""

    @pytest.mark.asyncio
    async def test_a_short_restart_around_the_end(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """Away 80 s around the Combo's end (on the dock at 3835 s), which
        sends its next mission message 22 minutes later: closed at the
        restart, as if Home Assistant had not been away."""
        played = await _play(hass, monkeypatch, "classic_combo_essential_ha_start_ends_low_battery.json",
                             freezer=freezer, away=(3820.0, 3900.0), repeats=False)
        (ended_at, result), = played.completed
        assert 3900 <= ended_at <= 3900 + 60
        (record,) = played.records
        assert (record.battery_start_pct, record.battery_end_pct) == (38, 13)
        assert (result, record.ended_by) == ("cancelled", "low_battery")
        assert record.end_unknown is None

    @pytest.mark.asyncio
    async def test_a_short_restart_and_a_silent_robot(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """Away 900-960 s; the j7 ended its zone run at 906 s and sends
        nothing after: recorded all the same."""
        played = await _play(hass, monkeypatch, "classic_j7_zone_app.json",
                             freezer=freezer, away=(900.0, 960.0), repeats=False)
        assert [r for _t, r in played.completed] == ["completed"]
        (record,) = played.records
        assert record.result == "completed"

    @pytest.mark.asyncio
    async def test_a_recharge_seen_running_counts_to_its_last_keep(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Charging from 2531 s, away from 3200 s: the recharge counts to
        the last keep before (fixes review of 4.9.0b5, C2)."""
        played = await _play(hass, monkeypatch, "classic_i7_plain_dock_recharge_bin_full.json",
                             freezer=freezer, away=(3200.0, 12000.0))
        (record,) = played.records
        assert 5 <= record.recharge_min <= 12

    @pytest.mark.asyncio
    async def test_away_from_the_recharge_to_after_the_end(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """The i7 was last seen charging on its way (from 2531 s); away
        from 2700 s to long after its end (9209 s). It charged, cleaned on
        and finished: not known here, so no reason given for its end, and
        the recharge ends when it was last seen."""
        played = await _play(hass, monkeypatch, "classic_i7_plain_dock_recharge_bin_full.json",
                             freezer=freezer, away=(2700.0, 12000.0))
        assert played.completed == []
        (record,) = played.records
        assert record.ended_by is None
        assert record.result == "completed"
        assert record.end_unknown is True
        # Charging from 2531 s, last seen at its keep by 2700 s: minutes.
        assert (record.recharge_min or 0) <= 3
        assert record.duration_min <= 4 + 2700 // 60


class TestAJ9AndABraavaTakingTurns:
    """@msva17's J9+ (Clean Base) and Braava jet m6 (#286), one room per
    mission from a Home Assistant script, the two taking turns: the first
    mopping robot in the corpus."""

    @pytest.mark.asyncio
    async def test_the_j9s_rooms(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """Four missions, each emptied at the end; the third went home
        for its full bin at 10899 s, was emptied and cleaned on."""
        played = await _play(hass, monkeypatch, "classic_j9_rooms_one_by_one_with_a_braava.json",
                             freezer=freezer)
        assert [i for _t, i in played.started] == ["localApp"] * 4
        assert [r for _t, r in played.completed] == ["completed"] * 4
        assert [r.ended_by for r in played.records] == [None] * 4

    @pytest.mark.asyncio
    async def test_the_bin_reported_full_after_the_drive_home(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """`hmMidMsn` at 10898.8 s, `bin.full` at 10899.3 s, `hmMidMsn`
        again at 10978 s. Ended there: not on its battery (42 %)."""
        played = await _play(
            hass, monkeypatch, "classic_j9_rooms_one_by_one_with_a_braava.json", freezer=freezer,
            until=10980.0, then=({"t": 11000.0, "reported": {"cleanMissionStatus": {
                "cycle": "none", "phase": "charge", "error": 0, "notReady": 0,
                "mssnStrtTm": 1796913140, "initiator": "localApp", "nMssn": 1395}}},),
        )
        assert played.records[-1].ended_by is None

    @pytest.mark.asyncio
    async def test_the_braavas_rooms(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """Three missions; the third got stuck at 15449 s (error 9), was
        freed and resumed by hand, cleaned on for 20 minutes and docked.
        The m6 counts the stuck in `bbrun.nStuck` only at the end."""
        played = await _play(hass, monkeypatch, "classic_braava_m6_rooms_one_by_one.json",
                             freezer=freezer)
        assert [r for _t, r in played.completed] == ["completed", "completed", "stuck_and_resumed"]
        # Dated to the stuck, for the cloud's timeline to settle it.
        from datetime import datetime

        start = datetime.fromisoformat(json.loads(
            (RECORDINGS / "classic_braava_m6_rooms_one_by_one.json").read_text())["started_at"]).timestamp()
        assert abs(played.records[2].stuck_at_ts - (start + 15449)) < 60


class TestARoomItCouldNotReach:
    """@msva17's j7+ on 4.9.1b4 (#286), six rooms one per mission. To room
    2 it drove, turned back after 47 s, tried again and went home: it never
    vacuumed (`operatingMode` 0 and 1, never 2), noted pause 48 (path
    blocked) and counted the mission in `nStuck`, 164 to 165. Room 0
    recharged in the middle."""

    RECORDING = "classic_j7_clean_base_rooms_path_blocked_recharge_b4.json"

    async def _records(self, hass, monkeypatch, freezer):
        played = await _play(hass, monkeypatch, self.RECORDING, freezer=freezer)
        assert len(played.started) == len(played.completed) == 6
        return played, {r.zones[0]: r for r in played.records}

    @pytest.mark.asyncio
    async def test_it_is_abandoned_and_teaches_auto_nothing(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        from custom_components.roomba_plus.battery_wait import Room, room_use
        from custom_components.roomba_plus.mission_result import mission_outcome

        played, by_room = await self._records(hass, monkeypatch, freezer)
        assert mission_outcome(by_room["Room 2"])["type"] == "stuck_abandoned"
        assert by_room["Room 2"].duration_min == 5
        assert by_room["Room 2"].battery_used_pct > 0
        assert room_use(played.records, Room("2", "Room 2")) is None

    @pytest.mark.asyncio
    async def test_it_is_not_reported_as_completed(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """`room_completed` fired for it and the record listed it as
        cleaned: backing off the dock counted as working in the room."""
        played, by_room = await self._records(hass, monkeypatch, freezer)
        assert "Room 2" not in played.rooms
        assert len(played.rooms) == 5
        assert by_room["Room 2"].last_cleaned_rooms == []
        assert by_room["Room 0"].last_cleaned_rooms == ["Room 0"]

    @pytest.mark.asyncio
    async def test_the_recharged_room_teaches_auto_both_legs(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Left at 46, docked at about 13, out again at about 62, done at
        about 52: @msva17's Home Assistant said 44 %."""
        from custom_components.roomba_plus.battery_wait import Room, room_use

        played, by_room = await self._records(hass, monkeypatch, freezer)
        room_0 = by_room["Room 0"]
        assert (room_0.result, room_0.battery_recharged) == ("completed", True)
        assert room_0.duration_min == pytest.approx(84, abs=1)
        assert room_0.recharge_min == pytest.approx(46, abs=1)
        assert room_0.battery_used_pct == pytest.approx(44, abs=4)
        assert room_use(played.records, Room("0", "Room 0")) == room_0.battery_used_pct


class TestARoomItCouldNotReachAndDroveHomeFrom:
    """@msva17's j7+ on 4.9.2b1 (#426), room 3 tried twice. The first
    time the way was blocked: it drove home itself, noted pause 48 and
    counted mission 667 as failed (`nMssnF`). `nStuck` came after the end,
    and the periodic recheck saw it before the end was confirmed. The
    second time it got in; the recording ends while it cleans."""

    @pytest.mark.asyncio
    async def test_it_did_not_resume(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        from custom_components.roomba_plus.mission_result import mission_outcome

        played = await _play(
            hass, monkeypatch, "classic_j7_clean_base_room_blocked_then_entered_b1.json",
            freezer=freezer)
        assert len(played.started) == 2
        assert [r for _t, r in played.completed] == ["stuck_and_abandoned"]
        (record,) = played.records
        assert mission_outcome(record)["type"] == "stuck_abandoned"
        assert record.last_cleaned_rooms == []
        assert played.rooms == []


class TestABraavaWithItsLidOpened:
    """@msva17's Braava jet m6 on 4.9.1b4 (#286), four rooms one per
    mission. In the fourth its lid was opened after 85 s (error 45);
    46 s later it was closed and resumed, and it finished the room."""

    @pytest.mark.asyncio
    async def test_it_resumed_and_its_battery_counts_for_auto(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        from custom_components.roomba_plus.battery_wait import Room, room_use

        played = await _play(hass, monkeypatch, "classic_braava_m6_rooms_lid_opened_b4.json",
                             freezer=freezer)
        assert [r for _t, r in played.completed] == ["completed"] * 3 + ["stuck_and_resumed"]
        assert [r.duration_min for r in played.records] == [45, 21, 55, 61]
        # What @msva17's Home Assistant recorded, with a clock learned before.
        for record, used in zip(played.records, (25, 7, 24, 26), strict=True):
            assert record.battery_used_pct == pytest.approx(used, abs=4)
        kitchen = played.records[3]
        assert (kitchen.error_code, kitchen.self_recovered) == (45, True)
        assert room_use(played.records, Room("10", "Room 10")) == kitchen.battery_used_pct


class TestAPlainDock:
    """@azeiop's i7 on a plain dock, both missions from an app favorite
    that names no map."""

    @pytest.mark.asyncio
    async def test_a_floor_without_a_dock(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """Upstairs: hmPostMsn, then `stop` -- there is no dock to reach."""
        played = await _play(hass, monkeypatch, "classic_i7_app_favorite_no_map_no_dock.json", freezer=freezer)
        record = _one_mission(played, "rmtApp", "completed")
        assert record.duration_min == 31
        assert record.battery_recharged is False

    @pytest.mark.asyncio
    async def test_a_recharge_and_a_bin_full_return(self, hass, monkeypatch, freezer, enable_custom_integrations):
        played = await _play(hass, monkeypatch, "classic_i7_plain_dock_recharge_bin_full.json", freezer=freezer)
        record = _one_mission(played, "rmtApp", "completed")
        assert record.duration_min == 147

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("reload_at", "reboot"), [
        (1500.0, False), (2700.0, False), (4000.0, False), (4000.0, True),
    ], ids=["cleaning", "recharging", "later-in-the-recharge", "host-rebooted-in-the-recharge"])
    async def test_a_restart_in_the_mission_changes_nothing(
        self, hass, monkeypatch, freezer, enable_custom_integrations, reload_at, reboot,
    ):
        """Home Assistant restarted while the robot cleaned, as it began
        to charge (`charge` from 2531 s), or later in the recharge, also
        with the host rebooted (review, S1): still one start, and the
        record as without the restart (4.9-1)."""
        played = await _play(hass, monkeypatch, "classic_i7_plain_dock_recharge_bin_full.json",
                             freezer=freezer, reload_at=reload_at, reboot=reboot)
        assert [i for _t, i in played.started] == ["rmtApp"]
        # The map hears of the mission again from the new entry's
        # MissionFlow, and of its end once (review, C6).
        assert played.flow == ["MissionStarted", "MissionStarted", "MissionEnded"]
        assert [r for _t, r in played.completed] == ["completed"]
        (record,) = played.records
        assert record.duration_min == 147
        assert record.battery_start_pct == 56
        assert record.battery_recharged is True
        assert record.recharge_min == pytest.approx(56, abs=2)

    @pytest.mark.asyncio
    async def test_a_mission_ended_after_a_trip_for_the_bin_is_not_on_its_battery(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """At 8318 s the i7 drives home in `hmMidMsn` for its full bin.
        Ended there instead of emptied: cancelled, but not on a low
        battery (review of 4.9.0b5, S2)."""
        played = await _play(
            hass, monkeypatch, "classic_i7_plain_dock_recharge_bin_full.json", freezer=freezer,
            until=8400.0, then=({"t": 8500.0, "reported": {"cleanMissionStatus": {
                "cycle": "none", "phase": "charge", "nMssn": 811, "error": 0, "notReady": 0,
                "initiator": "rmtApp", "mssnStrtTm": 1796718389}}},),
        )
        (record,) = played.records
        assert record.ended_by is None

    @pytest.mark.asyncio
    async def test_the_recharge_is_counted(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """`charge` from 2531 s to 5902 s, `rechrgTm` set: 56 minutes."""
        played = await _play(hass, monkeypatch, "classic_i7_plain_dock_recharge_bin_full.json", freezer=freezer)
        (record,) = played.records
        assert record.battery_recharged is True
        assert record.recharge_min == pytest.approx(56, abs=2)


class TestACleanBase:

    @pytest.mark.asyncio
    async def test_a_scheduled_run(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """@djdelorie's j7+: four rooms on a schedule, the bin emptied."""
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_scheduled.json", freezer=freezer)
        record = _one_mission(played, "schedule", "completed")
        assert record.last_cleaned_rooms == ["Room 13", "Room 9", "Room 12", "Room 2"]
        assert played.rooms[:3] == ["Room 13", "Room 9", "Room 12"]
        # The map its rooms were asked for on, for `retry_missed_rooms` (I39).
        assert record.requested_map_id == "map-1"

    @pytest.mark.asyncio
    async def test_every_room_completes(self, hass, monkeypatch, freezer, enable_custom_integrations):
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_scheduled.json", freezer=freezer)
        assert played.rooms == ["Room 13", "Room 9", "Room 12", "Room 2"]

    @pytest.mark.asyncio
    async def test_a_restart_on_the_way_home_keeps_the_last_room(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Home Assistant restarted while the robot drove home from Room 2
        (review, C2): whether it cleaned there survives the restart."""
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_scheduled.json",
                             freezer=freezer, reload_at=2400.0)
        assert played.rooms == ["Room 13", "Room 9", "Room 12", "Room 2"]

    @pytest.mark.asyncio
    async def test_without_an_account_the_last_rooms_time_is_in_the_record(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Learned before the record is written, so the record's
        `room_learning` shows Room 2 (id 2) too (review, C1)."""
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_scheduled.json",
                             freezer=freezer, account=False)
        (record,) = played.records
        assert [r["room"] for r in record.room_learning] == ["13", "9", "12", "2"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("end", ["stop", "hmUsrDock"], ids=["stopped", "sent-home"])
    async def test_a_last_room_it_did_not_finish_is_not_completed(
        self, hass, monkeypatch, freezer, enable_custom_integrations, end,
    ):
        """The same run, but stopped in Room 2, or sent home from it,
        instead of finishing (`hmPostMsn`): no `room_completed` for a room
        the robot left unfinished (review of S3, S1)."""
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_scheduled.json",
                             phases={"hmPostMsn": end}, freezer=freezer)
        assert played.rooms == ["Room 13", "Room 9", "Room 12"]

    @pytest.mark.asyncio
    async def test_a_room_from_the_app(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """@nareso's j7+: one region from the app."""
        played = await _play(hass, monkeypatch, "classic_j7_zone_app.json", freezer=freezer)
        record = _one_mission(played, "rmtApp", "completed")
        assert record.last_cleaned_rooms == ["Room 22"]

    @pytest.mark.asyncio
    async def test_a_recharge_then_the_rest(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """@msva17's J7+, recorded from the drive home to recharge."""
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_recharge_evac.json", freezer=freezer)
        record = _one_mission(played, "localApp", "completed")
        assert record.duration_min == 70

    @pytest.mark.asyncio
    async def test_its_recharge_is_counted(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """`charge` from 279 s to 2844 s, `rechrgTm` set: 43 minutes."""
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_recharge_evac.json", freezer=freezer)
        (record,) = played.records
        assert record.recharge_min == pytest.approx(43, abs=2)

    @pytest.mark.asyncio
    async def test_three_bin_full_returns_and_a_recharge(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """@msva17's J9+: the Clean Base empties the bin three times in
        the mission and once at its end (the #283 case)."""
        played = await _play(hass, monkeypatch, "classic_j9_clean_base_evacs_recharge.json", freezer=freezer)
        record = _one_mission(played, "localApp", "completed")
        assert record.duration_min == 98

    @pytest.mark.asyncio
    async def test_ended_after_its_bin_was_emptied_is_not_on_its_battery(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Home at 1164 s for its full bin (`hmMidMsn`), emptied, then
        ended on the dock instead of cleaning on: not a low battery
        (review of 4.9.0b5, S2)."""
        played = await _play(
            hass, monkeypatch, "classic_j9_clean_base_evacs_recharge.json", freezer=freezer,
            until=1307.0, then=({"t": 1400.0, "reported": {"cleanMissionStatus": {
                "cycle": "none", "phase": "charge", "error": 0, "notReady": 0,
                "mssnStrtTm": 1796744509, "initiator": "localApp", "nMssn": 1388}}},),
        )
        (record,) = played.records
        assert record.ended_by is None

    @pytest.mark.asyncio
    async def test_home_for_its_bin_and_its_battery_at_once(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """At 2381 s the j9 drives home with a full bin on 20 %, empties
        it and recharges (`rechrgTm` from 2535 s). Ended there: on its
        battery (fixes review of 4.9.0b5, S2)."""
        played = await _play(
            hass, monkeypatch, "classic_j9_clean_base_evacs_recharge.json", freezer=freezer,
            until=2600.0, then=({"t": 2700.0, "reported": {"cleanMissionStatus": {
                "cycle": "none", "phase": "charge", "error": 0, "notReady": 0,
                "mssnStrtTm": 1796744509, "initiator": "localApp", "nMssn": 1388}}},),
        )
        (record,) = played.records
        assert record.ended_by == "low_battery"

    @pytest.mark.asyncio
    async def test_the_j9_recharge_is_counted(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """`charge` with `rechrgTm` from 2531 s to 5129 s: 43 minutes."""
        played = await _play(hass, monkeypatch, "classic_j9_clean_base_evacs_recharge.json", freezer=freezer)
        (record,) = played.records
        assert record.recharge_min == pytest.approx(43, abs=2)

    @pytest.mark.asyncio
    async def test_stuck_then_a_manual_empty(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """@charchess's j7+: error 1010 on the way home at 6 %, then put on
        the dock by hand. The button press is a mission of its own
        (`initiator: manual`) and leaves the failed one as it was. The
        robot counts that one as failed (`nMssnF` 150 -> 151): it cleaned
        nothing, and is not a completed mission (#339)."""
        played = await _play(hass, monkeypatch, "classic_j7_stuck_then_manual_evac.json", freezer=freezer)
        assert [i for _t, i in played.started] == ["localApp", "manual"]
        assert [r for _t, r in played.completed] == ["stuck_and_abandoned", "cancelled"]
        assert played.flow == ["MissionStarted", "MissionEnded"] * 2
        failed, manual = played.records
        assert (failed.result, failed.error_code) == ("stuck_and_abandoned", 1010)
        assert manual.initiator == "manual"


class TestStuckIsSaid:
    """Discussion #307: on Classic only a robot gone silent fired the
    stuck event, not one that reports being stuck."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name, error", [
        # @charchess's j7+, stuck on the way home, off and on for 100 s.
        ("classic_j7_stuck_then_manual_evac.json", 1010),
        # @msva17's Braava m6, freed after 46 s.
        ("classic_braava_m6_rooms_one_by_one.json", 9),
    ])
    async def test_once_when_the_robot_says_so(
        self, hass, monkeypatch, freezer, enable_custom_integrations, name, error,
    ):
        from pytest_homeassistant_custom_component.common import async_capture_events

        events = async_capture_events(hass, "roomba_plus_stuck")
        await _play(hass, monkeypatch, name, freezer=freezer)
        [event] = events
        assert event.data["phase"] == "stuck"
        assert event.data["error"] == error
        assert event.data["minutes_stuck"] is None

    @pytest.mark.asyncio
    async def test_a_restart_while_it_is_stuck_does_not_say_it_again(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        from pytest_homeassistant_custom_component.common import async_capture_events

        events = async_capture_events(hass, "roomba_plus_stuck")
        await _play(hass, monkeypatch, "classic_braava_m6_rooms_one_by_one.json",
                    freezer=freezer, reload_at=15470)
        assert len(events) == 1

    @pytest.mark.asyncio
    async def test_a_mission_without_trouble_says_nothing(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        from pytest_homeassistant_custom_component.common import async_capture_events

        events = async_capture_events(hass, "roomba_plus_stuck")
        await _play(hass, monkeypatch, "classic_j7_clean_base_rooms_evac_b7.json", freezer=freezer)
        assert events == []


class TestASilentCleanBase:
    """@chebedewel's J7+: two rooms from Home Assistant. The Clean Base
    reported every value empty at setup and answered at the bin run.
    4.8.5 reloaded the entry there and reported the mission as started
    again; since 4.8.7 the reload waits until the robot is idle on its
    dock (tests/test_capabilities.py replays it with the reload)."""

    @pytest.mark.asyncio
    async def test_the_mission_completes(self, hass, monkeypatch, freezer, enable_custom_integrations):
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_rooms_evac.json", freezer=freezer)
        assert [r for _t, r in played.completed] == ["completed"]
        (record,) = played.records
        assert record.last_cleaned_rooms == ["Room 7", "Room 8"]

    @pytest.mark.asyncio
    async def test_it_starts_once(self, hass, monkeypatch, freezer, enable_custom_integrations):
        played = await _play(hass, monkeypatch, "classic_j7_clean_base_rooms_evac.json", freezer=freezer)
        assert [i for _t, i in played.started] == ["localApp"]


class TestASilentCleanBaseOnB7:
    """@chebedewel's J7+ again, on 4.9.0b7: the same two rooms from Home
    Assistant, the bin emptied at the end. "Nothing special to report,
    everything was normal." The Clean Base is known from the start now.
    The start carries the map version of the app's favourite or schedule
    (261206T080635), five days older than the robot's own (261211T022625),
    and the robot cleans with it (#294: a j8+ refused an older one)."""

    NAME = "classic_j7_clean_base_rooms_evac_b7.json"

    @pytest.mark.asyncio
    async def test_the_mission_completes_once(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        played = await _play(hass, monkeypatch, self.NAME, freezer=freezer)
        assert [i for _t, i in played.started] == ["localApp"]
        assert [r for _t, r in played.completed] == ["completed"]
        assert played.flow == ["MissionStarted", "MissionEnded"]
        (record,) = played.records
        assert record.last_cleaned_rooms == ["Room 7", "Room 8"]


class TestTwoRechargesInOneMission:
    """@travisboss's i8+ on a Clean Base, a whole-home clean from Home
    Assistant, mission 846, four hours. Home on 16 % at 3190 s, the bin
    emptied, charged from 3279 s (`rechrgTm` set) and away at 7680 s;
    home for a full bin at 9751 s, emptied, 3 s on the dock without
    `rechrgTm`, away; home on 24 % at 10650 s, charged from 10761 s to
    14073 s; `hmPostMsn` at 14551 s, emptied, done at 14668 s."""

    NAME = "classic_i8_clean_base_two_recharges_bin_full.json"

    @pytest.mark.asyncio
    async def test_one_mission_with_both_recharges(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        played = await _play(hass, monkeypatch, self.NAME, freezer=freezer)
        record = _one_mission(played, "localApp", "completed")
        # 1797177606 to the end at 14668 s: 244.5 minutes.
        assert record.duration_min == pytest.approx(245, abs=1)
        assert record.battery_start_pct == 100
        assert record.battery_recharged is True
        # 73.3 and 55.2 minutes on the dock; the stop for the bin is not one.
        assert record.recharge_min == pytest.approx(128, abs=2)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reload_at", [5000.0, 9855.0, 12000.0],
                             ids=["first-recharge", "bin-stop", "second-recharge"])
    async def test_a_restart_on_the_dock_changes_nothing(
        self, hass, monkeypatch, freezer, enable_custom_integrations, reload_at,
    ):
        """Restarted while the robot sat on the dock mid-mission: still
        one start and one end, and the same record."""
        played = await _play(hass, monkeypatch, self.NAME, freezer=freezer,
                             reload_at=reload_at)
        assert [i for _t, i in played.started] == ["localApp"]
        assert [r for _t, r in played.completed] == ["completed"]
        (record,) = played.records
        assert record.duration_min == pytest.approx(245, abs=1)
        assert record.recharge_min == pytest.approx(128, abs=2)


# ── Prime ── The timers run on the recording's time, so the history is read as often as
# in use and answered as the robot did then. Events are counted from the end of the
# setup, which reads the history from before.


async def _play_prime(
    hass: Any, monkeypatch: pytest.MonkeyPatch, freezer: Any, name: str, sku: str,
) -> _Played:
    recording = json.loads((RECORDINGS / name).read_text(encoding="utf-8"))
    played = _Played()
    replay = PrimeReplay(hass, monkeypatch)
    entry = await replay.setup_from(recording, sku=sku)
    bus = hass.bus
    bus.async_listen("roomba_plus_mission_started", lambda e: played.started.append(
        (replay.elapsed, e.data.get("mission_number"))))
    bus.async_listen("roomba_plus_mission_completed", lambda e: played.completed.append(
        (replay.elapsed, e.data.get("mission_id"))))
    bus.async_listen("roomba_plus_room_completed", lambda e: played.rooms.append(
        e.data.get("room_id")))
    await replay.play(recording, freezer=freezer)
    store = entry.runtime_data.mission_store
    played.records = [replace(r) for r in (store.records if store else [])]
    archive = entry.runtime_data.prime_mission_archive
    played.archive = [replace(r) for r in (archive.records if archive else [])]
    await replay.unload()
    return played


def _record(played: _Played, number: int) -> dict[str, Any]:
    """The record of mission `number`: by its id where the history gave
    no mission id, by its number where it did (@tmendo's Mini)."""
    (record,) = [r for r in played.records
                 if str(r.id).startswith(f"p_nmssn_{number}_")
                 or r.number == number]
    return record


class TestAPrimeCombo:
    """@tar-gezed's Roomba Plus 416 Combo on an AutoWash dock: one room,
    vacuum and mop, from the app. Mission 46. The robot drove to the dock
    for a pad wash in the middle of the room, came back, finished, had
    the bin emptied and the pads dried."""

    NAME = "prime_combo_416_app_padwash_mid_mission.json"

    @pytest.mark.asyncio
    async def test_one_mission(self, hass, monkeypatch, freezer, enable_custom_integrations):
        played = await _play_prime(hass, monkeypatch, freezer, self.NAME, "G282240")
        assert [n for _t, n in played.started] == [46]
        record = _record(played, 46)
        assert [m for _t, m in played.completed] == [record.id]
        assert (record.result, record.initiator) == ("completed", "rmtApp")
        assert record.evac_count == 1

    @pytest.mark.asyncio
    async def test_the_room_is_completed_once(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """`finEvents`: room 13 with status 1 at the drive to the pad
        wash (travel reason 11), again with status 0 at the end."""
        played = await _play_prime(hass, monkeypatch, freezer, self.NAME, "G282240")
        assert played.rooms == ["13"]


class TestAPrimeComboFromHomeAssistant:
    """@NHastings2's Prime Combo, started from Home Assistant: mission
    170, a pad wash, the bin emptied. The recording begins in the middle
    of the mission, so there is no start to see."""

    NAME = "prime_combo_ha_padwash_evac.json"

    @pytest.mark.asyncio
    async def test_one_mission(self, hass, monkeypatch, freezer, enable_custom_integrations):
        """The robot is home at 2153 s; iRobot's history has the mission
        228 s later, and Home Assistant reports it then."""
        played = await _play_prime(hass, monkeypatch, freezer, self.NAME, "N185240")
        assert played.started == []
        record = _record(played, 170)
        assert [m for _t, m in played.completed] == [record.id]
        ((at, _id),) = played.completed
        assert 2153 < at <= 2153 + 228 + 15
        assert (record.result, record.initiator) == ("completed", "localApp")
        assert record.evac_count == 1
        assert "13" in played.rooms


class TestAPrimeComboThatGotStuck:
    """@jouwdan's 775 Combo, #288: four rooms from the app, mission 18. In the third it
    drove to the dock to empty its bin and refill its water, and came back. In the fourth
    something caught in the rollers (error 2); it was lifted, freed and resumed in the app.
    81 minutes, all four rooms cleaned."""

    NAME = "prime_combo_775_app_rooms_stuck_resumed.json"
    SKU = "X775040"   # placeholder: the recording names the prefix only
    #: The seconds of the recording at the start, and when the robot was back in room 19.
    START, BACK_IN_THE_THIRD_ROOM = 9732, 13796

    @pytest.mark.asyncio
    async def test_it_is_one_completed_mission(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        stuck: list[Any] = []
        hass.bus.async_listen("roomba_plus_stuck", lambda e: stuck.append(e.data["error"]))
        played = await _play_prime(hass, monkeypatch, freezer, self.NAME, self.SKU)
        assert [n for _t, n in played.started] == [18]
        assert stuck == [2]
        record = _record(played, 18)
        ((at, mission),) = played.completed
        assert mission == record.id and at == pytest.approx(self.START + 81 * 60, abs=30)
        assert (record.result, record.initiator, record.duration_min, record.area_sqft,
                record.evac_count) == ("completed", "localApp", 81, 484, 2)
        outcome = mission_outcome(record)
        assert outcome is not None and outcome["missed_rooms"] == []

    @pytest.mark.asyncio
    async def test_a_room_left_for_the_dock_is_done_after_the_return(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Room 19 has status 1 at the drive to the dock and 0 after the second visit."""
        done: dict[str, float] = {}
        clock = shared_clock(hass)
        hass.bus.async_listen("roomba_plus_room_completed", lambda e: done.setdefault(
            e.data["room_id"], clock.elapsed))
        played = await _play_prime(hass, monkeypatch, freezer, self.NAME, self.SKU)
        assert played.rooms == ["10", "11", "19", "20"]
        assert done["19"] > self.BACK_IN_THE_THIRD_ROOM

    @pytest.mark.asyncio
    async def test_the_time_stuck_is_not_cleaning_time(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """`finEvents`: 348 s in room 20, with a `pause` of 131 s."""
        played = await _play_prime(hass, monkeypatch, freezer, self.NAME, self.SKU)
        durations = _record(played, 18).room_durations_sec
        assert durations is not None and durations["20"] == 348 - 131


class TestAPrimeWithRooms:
    """@LasseBSJ's Prime (x185040): three rooms from the app, the bin
    emptied. Mission 225. `finEvents` lists rooms 15, 12 and 14; the live
    events never name 14. iRobot's history does not have the mission
    within the 70 s the recording runs after the end, so its completion
    is not part of this recording."""

    NAME = "prime_x1_app_rooms_evac.json"

    @pytest.mark.asyncio
    async def test_it_starts_once(self, hass, monkeypatch, freezer, enable_custom_integrations):
        played = await _play_prime(hass, monkeypatch, freezer, self.NAME, "X185040")
        assert [n for _t, n in played.started] == [225]
        assert played.completed == []

    @pytest.mark.asyncio
    async def test_each_room_is_completed_once(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        played = await _play_prime(hass, monkeypatch, freezer, self.NAME, "X185040")
        assert sorted(played.rooms) == ["12", "14", "15"]


class TestARoombaMini:
    """A Roomba Mini on a plain dock: 11 rooms without a recharge, home with phase
    `hmUsrDock`. Every timeline message carries the start command again: dozens, but
    one command. `area` is 10 in every room and `totalArea` the running total of the
    mission."""

    NAME = "prime_mini_ha_whole_home_evac.json"
    SKIPS = "prime_mini_ha_rooms_first_and_last_skipped.json"
    SKU = "F150000"   # placeholder: the recording names the prefix only

    @pytest.mark.asyncio
    async def test_one_mission_completed_from_home_assistant(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Home at 7398 s; the history has the mission at its next read."""
        played = await _play_prime(hass, monkeypatch, freezer, self.NAME, self.SKU)
        assert [n for _t, n in played.started] == [162]
        record = _record(played, 162)
        ((at, mission),) = played.completed
        assert mission == record.id and 7398 < at <= 7398 + 30
        assert (record.result, record.initiator, record.area_sqft,
                record.duration_min) == ("completed", "localApp", 775, 96)

    @pytest.mark.asyncio
    async def test_sent_home_after_the_mission_is_no_mission(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """@tmendo on 4.9.0, 24 December 2026: three minutes after the end
        he sent the robot home. The drive reports what the one at the end
        of the recorded mission did, with that mission's number and id."""
        from custom_components.roomba_plus.mission_status import MissionStatus
        from custom_components.roomba_plus.prime_coordinator import prime_reported_state

        recording = json.loads((RECORDINGS / self.NAME).read_text(encoding="utf-8"))
        reports = [m["reported"] for m in recording["messages"]
                   if m.get("shadow") == "ro-currentstate" and "cleanMissionStatus" in m["reported"]]
        drive = next(r for r in reports if r["cleanMissionStatus"]["cycle"] == "dock")
        replay = PrimeReplay(hass, monkeypatch)
        entry = await replay.setup_from(recording, sku=self.SKU)
        coordinator = entry.runtime_data.prime_status_coordinator
        started, active = [], []
        hass.bus.async_listen("roomba_plus_mission_started", started.append)
        coordinator.async_add_listener(lambda: active.append((
            coordinator.data["ro-currentstate"]["cleanMissionStatus"]["cycle"],
            MissionStatus.of(prime_reported_state(entry.runtime_data)).in_progress,
        )))
        try:
            await replay.play(recording, freezer=freezer)
            assert ("dock", True) in active   # the drive at the end is part of the mission
            active.clear()
            end = replay.elapsed
            await replay.shadow(end + 180, "ro-currentstate", drive)
            await replay.shadow(end + 300, "ro-currentstate", reports[-1])
            assert active == [("dock", False), ("none", False)]
            assert len(started) == 1
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    async def test_a_bin_emptied_from_the_app_is_no_cleaning(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Mission 160 is `evac` from the app with no running time, and
        repeats the 279 sqft of 159. The archive keeps it as `evac_only`
        with no area; the missions are 159, 161 and 162."""
        played = await _play_prime(hass, monkeypatch, freezer, self.NAME, self.SKU)
        assert sorted(r.number for r in played.records) == [159, 161, 162]
        (evac,) = [r for r in played.archive if r.number == 160]
        assert (evac.result, evac.area_sqft) == ("evac_only", 0)

    @pytest.mark.asyncio
    async def test_each_room_is_completed_once(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        played = await _play_prime(hass, monkeypatch, freezer, self.NAME, self.SKU)
        assert played.rooms == [
            "1", "0", "6", "9", "3", "4", "7", "10", "2", "8", "12"]

    @pytest.mark.asyncio
    async def test_a_room_he_stopped_in_is_not_completed(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Mission 169: paused after 45 s in room 4 and stopped, which the
        robot reports as status 5, then sent home."""
        played = await _play_prime(
            hass, monkeypatch, freezer, "prime_mini_ha_room_stopped_sent_home.json", self.SKU)
        assert [n for _t, n in played.started] == [169]
        assert played.rooms == []

    @pytest.mark.asyncio
    async def test_a_room_done_after_a_restart_is_completed(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Mission 170, from the restart of Home Assistant in room 4 on.
        The first timeline message is the drive home eight minutes later."""
        played = await _play_prime(
            hass, monkeypatch, freezer, "prime_mini_ha_room_restart_2_after.json", self.SKU)
        assert played.started == []
        assert played.rooms == ["4"]

    @pytest.mark.asyncio
    async def test_up_to_that_restart_nothing_is_completed(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """The same mission before the restart: the robot is in room 4."""
        played = await _play_prime(
            hass, monkeypatch, freezer, "prime_mini_ha_room_restart_1_before.json", self.SKU)
        assert played.rooms == []

    @pytest.mark.asyncio
    async def test_a_skipped_room_is_not_and_two_passes_are_one(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Mission 171: room 4 skipped after 47 s (status 7), then room 10
        in two passes, each an event of its own with status 0."""
        played = await _play_prime(
            hass, monkeypatch, freezer,
            "prime_mini_ha_room_skipped_then_two_passes.json", self.SKU)
        assert played.rooms == ["10"]
        record = _record(played, 171)
        assert (record.skipped_rooms, record.rooms_cleaned) == (["4"], ["10"])
        assert mission_outcome(record)["type"] == "completed_with_skips"
        assert rooms_left_out(None, record) == ["4"]

    @pytest.mark.asyncio
    async def test_the_first_and_the_last_room_skipped(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """Mission 172, four rooms: 4 and 8 skipped by the button, 3 and 1
        finished. After the last skip the robot drove home by itself."""
        played = await _play_prime(hass, monkeypatch, freezer, self.SKIPS, self.SKU)
        assert [n for _t, n in played.started] == [172]
        record = _record(played, 172)
        assert [m for _t, m in played.completed] == [record.id]
        assert played.rooms == ["3", "1"]
        assert sorted(record.skipped_rooms) == ["4", "8"]
        assert mission_outcome(record)["type"] == "completed_with_skips"

    @pytest.mark.asyncio
    async def test_the_current_room_is_the_robots_not_the_clocks(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """@tmendo on 4.9.1b6, 26 December 2026, mission 172: the display
        had moved to the bedroom while the robot was still in the hallway,
        and he skipped the wrong room by it (at 367 s). With 300 s as the
        estimate for each room, the clock is ahead of the robot in all of
        them; the display follows its drives, and stays on the way home."""
        from custom_components.roomba_plus.sensor_rooms import (
            _resolve_smart_tier_room_state,
        )

        recording = json.loads((RECORDINGS / self.SKIPS).read_text(encoding="utf-8"))
        rooms = {"4": "Hallway", "3": "Bedroom", "1": "Office", "8": "Kitchen"}
        replay = PrimeReplay(hass, monkeypatch)
        entry = await replay.setup_from(recording, sku=self.SKU)
        data = entry.runtime_data
        data.prime_room_names = dict(rooms)
        data.prime_time_estimates = None   # so the measured times count
        data.robot_profile_store.room_estimate_cache = {
            f"{name}|x": 300.0 for name in rooms.values()}
        store = data.mission_timer_store
        seen: list[tuple[int, str, str]] = []

        def _look() -> None:
            state = _resolve_smart_tier_room_state(entry)
            now = (state.get("current_room"), state.get("current_room_source"))
            if now[0] and (not seen or seen[-1][1:] != now):
                seen.append((round(replay.elapsed), *now))

        try:
            for message in recording["messages"]:
                t = float(message["t"])
                if store.mission_id is not None and not store.planned_rooms:
                    # The plan of a start from Home Assistant.
                    store.set_mission_plan(
                        store.mission_id, list(rooms.values()), 1200.0, hass,
                        entry.entry_id, room_estimates_sec=[300.0] * 4)
                while replay.elapsed + 15 < t:
                    await replay.run_timers_until(replay.elapsed + 15, freezer)
                    _look()
                await replay.run_timers_until(t, freezer)
                if message["source"] == "shadow":
                    await replay.shadow(t, message["shadow"], message["reported"])
                elif message["source"] == "timeline":
                    await replay.timeline(t, message["payload"])
                _look()
        finally:
            await replay.unload()
        assert seen == [
            (14, "Hallway", "estimate"),   # the plan, before the robot named a room
            (26, "Hallway", "position"), (372, "Bedroom", "position"),
            (882, "Office", "position"), (1774, "Kitchen", "position"),
        ]

    @pytest.mark.asyncio
    async def test_a_restart_in_a_room_keeps_its_event(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """@tmendo, 24 December 2026: Home Assistant restarted while the
        robot cleaned a room, and the room never got its event. Here it
        restarts in room 3; the rooms done before are not repeated."""
        recording = json.loads((RECORDINGS / self.NAME).read_text(encoding="utf-8"))
        replay = PrimeReplay(hass, monkeypatch)
        entry = await replay.setup_from(recording, sku=self.SKU)
        rooms: list[str] = []
        hass.bus.async_listen(
            "roomba_plus_room_completed", lambda e: rooms.append(e.data["room_id"]))
        # Without the history reads: they play no part in the rooms.
        messages = [m for m in recording["messages"] if m["source"] != "history"]
        try:
            await replay.play({**recording, "messages": [m for m in messages if m["t"] < 4500]},
                              freezer=freezer)
            assert rooms == ["1", "0", "6", "9"]
            rooms.clear()
            assert await hass.config_entries.async_reload(entry.entry_id)
            await replay.play({**recording, "messages": [m for m in messages if m["t"] >= 4500]},
                              freezer=freezer)
            assert rooms == ["3", "4", "7", "10", "2", "8", "12"]
        finally:
            await replay.unload()
