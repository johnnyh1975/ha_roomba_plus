"""The last mission is recorded by itself, outlives a restart and is shared by hand."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from homeassistant.components.http.auth import async_sign_path
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.setup import async_setup_component

from custom_components.roomba_plus import last_mission as lm
from custom_components.roomba_plus import mission_recorder as mr
from custom_components.roomba_plus.const import CONF_RECORD_LAST_MISSION, DOMAIN
from tests.replay import BLID, PrimeReplay, Replay

OFF = {CONF_RECORD_LAST_MISSION: False}


def _mission(phase: str, cycle: str, number: int = 7) -> dict[str, Any]:
    return {"cleanMissionStatus": {"phase": phase, "cycle": cycle, "nMssn": number}}


DOCKED = _mission("charge", "none", 6)


async def _robot(hass, monkeypatch, options: dict[str, Any] | None = None, **state: Any) -> Replay:
    replay = Replay(hass, monkeypatch)
    await replay.setup({
        "name": "Robbie", "sku": "R980040", "softwareVer": "v2.4.17-138", "cap": {"pose": 1},
        "batPct": 100, **DOCKED, **state,
    }, options=options)
    return replay


async def _latest(hass, robot: Any) -> dict[str, Any] | None:
    last = lm.of(hass, robot.entry.entry_id)
    assert last is not None
    return await last.async_latest()


def _said(report: dict[str, Any]) -> list[dict[str, Any]]:
    return [m["reported"] for m in report["messages"]]


class TestAClassicMission:
    @pytest.mark.asyncio
    async def test_it_is_recorded_from_its_start_until_a_while_after_its_end(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        robot = await _robot(hass, monkeypatch)
        await robot.at(5, {"batPct": 99})
        assert await _latest(hass, robot) is None
        await robot.at(10, _mission("run", "clean"))
        await robot.at(20, {"batPct": 90})
        await robot.run_timers_until(1000, freezer)
        await robot.at(1000, _mission("charge", "none"))
        await robot.run_timers_until(1000 + lm.TAIL_SEC - 60, freezer)
        await robot.at(1000 + lm.TAIL_SEC - 60, {"batPct": 91})
        await robot.run_timers_until(1000 + lm.TAIL_SEC + 60, freezer)
        await robot.at(1000 + lm.TAIL_SEC + 61, {"batPct": 92})

        got = await _latest(hass, robot)
        # The state the first message changed, with what came before it.
        assert got["initial"]["batPct"] == 99
        assert got["initial"]["cleanMissionStatus"]["cycle"] == "none"
        assert _said(got) == [
            _mission("run", "clean"), {"batPct": 90}, _mission("charge", "none"), {"batPct": 91},
        ]
        assert got["messages"][0]["t"] == 0
        assert (got["running"], got["automatic"], got["from_start"]) == (False, True, True)
        assert BLID not in str(got) and "Robbie" not in str(got)
        await robot.unload()

    @pytest.mark.asyncio
    async def test_a_pause_between_two_rooms_does_not_cut_it(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        robot = await _robot(hass, monkeypatch)
        await robot.at(10, _mission("run", "clean"))
        await robot.at(60, _mission("charge", "none"))
        await robot.run_timers_until(300, freezer)
        await robot.at(300, _mission("run", "clean", 8))
        await robot.run_timers_until(300 + 2 * lm.TAIL_SEC, freezer)
        got = await _latest(hass, robot)
        assert got["running"] is True and len(got["messages"]) == 3
        await robot.unload()

    @pytest.mark.asyncio
    async def test_the_newest_replaces_the_one_before(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        robot = await _robot(hass, monkeypatch)
        for start, number in ((10, 7), (2000, 8)):
            await robot.run_timers_until(start, freezer)
            await robot.at(start, _mission("run", "clean", number))
            await robot.at(start + 60, _mission("charge", "none", number))
            await robot.run_timers_until(start + 120 + lm.TAIL_SEC, freezer)
        assert {m["cleanMissionStatus"]["nMssn"] for m in _said(await _latest(hass, robot))} == {8}
        await robot.unload()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cycle", ["dock", "evac"])
    async def test_driving_home_or_emptying_the_bin_is_no_mission(
        self, hass, monkeypatch, enable_custom_integrations, cycle,
    ):
        robot = await _robot(hass, monkeypatch)
        await robot.at(10, _mission("run", cycle))
        assert await _latest(hass, robot) is None
        await robot.unload()

    @pytest.mark.asyncio
    async def test_one_that_ran_before_the_setup_says_that_its_start_is_missing(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        robot = await _robot(hass, monkeypatch, **_mission("run", "clean"))
        await robot.at(10, {"batPct": 80})
        got = await _latest(hass, robot)
        assert got["from_start"] is False and _said(got) == [{"batPct": 80}]
        await robot.unload()

    @pytest.mark.asyncio
    async def test_it_replays_to_the_same_rooms_and_the_same_end(
        self, hass, monkeypatch, caplog, enable_custom_integrations,
    ):
        from tests.test_replay_field_mission import ThonnoRun, thonno_messages

        first = ThonnoRun(Replay(hass, monkeypatch), monkeypatch, caplog)
        await first.setup()
        for seconds, reported in thonno_messages():
            await first.at(seconds, reported)
        recording = await _latest(hass, first.replay)
        began = first.replay.elapsed - recording["messages"][-1]["t"]
        rooms, closed = dict(first.room_after), list(first.closed_at)
        await first.replay.unload()
        await hass.config_entries.async_remove(first.replay.entry.entry_id)
        await hass.async_block_till_done()

        second = ThonnoRun(Replay(hass, monkeypatch), monkeypatch, caplog)
        await second.setup_from(recording)
        for message in recording["messages"]:
            await second.at(float(message["t"]), message["reported"])
        assert list(second.room_after.values()) == list(rooms.values())[-len(second.room_after):]
        assert [t + began for t in second.closed_at] == [pytest.approx(t) for t in closed]
        await second.replay.unload()


class TestItOutlives:
    @pytest.mark.asyncio
    async def test_a_reload(self, hass, monkeypatch, enable_custom_integrations):
        robot = await _robot(hass, monkeypatch)
        await robot.at(10, _mission("run", "clean"))
        await robot.at(60, _mission("charge", "none"))
        assert await hass.config_entries.async_reload(robot.entry.entry_id)
        await hass.async_block_till_done()
        assert _said(await _latest(hass, robot)) == [
            _mission("run", "clean"), _mission("charge", "none"),
        ]
        await robot.unload()

    @pytest.mark.asyncio
    async def test_a_restart_of_home_assistant_which_unloads_nothing(
        self, hass, hass_storage, monkeypatch, enable_custom_integrations,
    ):
        robot = await _robot(hass, monkeypatch)
        await robot.at(10, _mission("run", "clean"))
        hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
        await hass.async_block_till_done()
        stored = hass_storage[f"{lm.STORAGE_KEY_PREFIX}_{robot.entry.entry_id}"]["data"]
        assert _said(stored) == [_mission("run", "clean")]
        await robot.unload()

    @pytest.mark.asyncio
    async def test_but_not_its_robot(
        self, hass, hass_storage, monkeypatch, enable_custom_integrations,
    ):
        robot = await _robot(hass, monkeypatch)
        await robot.at(10, _mission("run", "clean"))
        key = f"{lm.STORAGE_KEY_PREFIX}_{robot.entry.entry_id}"
        await robot.unload()
        assert key in hass_storage
        await hass.config_entries.async_remove(robot.entry.entry_id)
        await hass.async_block_till_done()
        assert key not in hass_storage

    @pytest.mark.asyncio
    async def test_a_full_disk_costs_the_recording_only(
        self, hass, monkeypatch, caplog, enable_custom_integrations,
    ):
        robot = await _robot(hass, monkeypatch)
        last = lm.of(hass, robot.entry.entry_id)

        async def _full(*_args: Any) -> None:
            raise OSError("no space left")

        for name in ("async_save", "async_load", "async_remove"):
            monkeypatch.setattr(last._store, name, _full)
        await robot.at(10, _mission("run", "clean"))
        await last._async_keep()
        assert "could not be stored" in caplog.text
        assert await last.async_latest() is None
        hass.config_entries.async_update_entry(robot.entry, options=OFF)
        await hass.async_block_till_done()
        assert "could not be deleted" in caplog.text
        await robot.unload()


class TestTheOption:
    @pytest.mark.asyncio
    async def test_switched_off_nothing_is_recorded(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        robot = await _robot(hass, monkeypatch, OFF)
        await robot.at(10, _mission("run", "clean"))
        assert await _latest(hass, robot) is None
        await robot.unload()

    @pytest.mark.asyncio
    async def test_switching_it_off_deletes_what_was_kept_and_on_records_again(
        self, hass, hass_storage, monkeypatch, enable_custom_integrations,
    ):
        robot = await _robot(hass, monkeypatch)
        await robot.at(10, _mission("run", "clean"))
        assert await hass.config_entries.async_reload(robot.entry.entry_id)
        await hass.async_block_till_done()
        key = f"{lm.STORAGE_KEY_PREFIX}_{robot.entry.entry_id}"
        assert key in hass_storage
        hass.config_entries.async_update_entry(robot.entry, options=OFF)
        await hass.async_block_till_done()
        await robot.at(20, {"batPct": 80})
        assert key not in hass_storage and await _latest(hass, robot) is None

        await robot.at(30, _mission("charge", "none"))
        hass.config_entries.async_update_entry(robot.entry, options={})
        await hass.async_block_till_done()
        await robot.at(40, _mission("run", "clean", 8))
        assert _said(await _latest(hass, robot)) == [_mission("run", "clean", 8)]
        await robot.unload()


class TestAPrimeMission:
    @staticmethod
    async def _prime(hass, monkeypatch) -> PrimeReplay:
        robot = PrimeReplay(hass, monkeypatch)
        await robot.setup({"ro-currentstate": {**DOCKED, "batPct": 100, "name": "Robbie"}})
        return robot

    @pytest.mark.asyncio
    async def test_the_timeline_may_come_before_the_state(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        robot = await self._prime(hass, monkeypatch)
        await robot.timeline(1, {"mission_id": "old", "event": []})
        await robot.timeline(200, {"mission_id": "M-1", "event": []})
        await robot.shadow(201, "ro-currentstate", _mission("run", "clean"))
        await robot.timeline(230, {"mission_id": "M-1", "event": []})
        got = await _latest(hass, robot)
        assert got["initial"]["shadows"]["ro-currentstate"] == {**DOCKED, "batPct": 100}
        assert [m["source"] for m in got["messages"]] == ["timeline", "shadow", "timeline"]
        assert "old" not in str(got["messages"]) and got["from_start"] is True
        await robot.unload()
        assert mr.prime_listeners(hass) == {}


class TestAHistoryReadAgain:
    def test_an_unchanged_one_points_to_the_first(self):
        rec = mr.MissionRecording(())
        for payload in ([{"nMssn": 1}], [{"nMssn": 1}], [{"nMssn": 2}], [{"nMssn": 2}]):
            rec.add_payload("history", payload)
        assert [m["payload"] for m in rec.messages] == [
            [{"nMssn": 1}], {"same_as_message": 0}, [{"nMssn": 2}], {"same_as_message": 2},
        ]


class TestAFaultOfOurs:
    @pytest.mark.asyncio
    async def test_it_does_not_reach_the_robots_messages(
        self, hass, monkeypatch, caplog, enable_custom_integrations,
    ):
        robot = await _robot(hass, monkeypatch)

        def _broken(*_args: Any) -> None:
            raise RuntimeError("broken")

        monkeypatch.setattr(lm.LastMission, "_begin", _broken)
        await robot.at(10, _mission("run", "clean"))
        assert "a message was not kept" in caplog.text
        mr.prime_listeners(hass)["e1"] = _broken
        mr.note(hass, "e1", "timeline", {})
        assert "a timeline message was not kept" in caplog.text
        await robot.unload()


class TestTheReport:
    @pytest.mark.asyncio
    async def test_it_is_prepared_with_what_is_known_and_no_id(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        robot = await _robot(hass, monkeypatch)
        await robot.at(10, _mission("run", "clean"))
        report = await _latest(hass, robot)
        url = urlsplit(lm.issue_url(robot.entry, report))
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        assert url.path == "/johnnyh1975/ha_roomba_plus/issues/new"
        assert query["template"] == "bug_report.yml"
        assert query["robot"] == "R980040, firmware v2.4.17-138"
        assert query["generation"] == "Classic (local)"
        assert query["version"] and query["ha_version"]
        assert lm.file_name(report) in query["what"]
        assert BLID not in url.query and "Robbie" not in url.query
        await robot.unload()

    @pytest.mark.parametrize(("robot", "says"), [
        ({"generation": "prime", "cloud": True}, "Prime (iRobot cloud)"),
        ({"generation": "classic", "cloud": True}, "Classic (local) with an iRobot account"),
    ])
    def test_its_connection_is_an_answer_of_the_form(self, robot, says):
        from pathlib import Path

        from tests.config_entries import make_entry

        form = Path(".github/ISSUE_TEMPLATE/bug_report.yml").read_text(encoding="utf-8")
        query = parse_qs(urlsplit(lm.issue_url(make_entry(), {"robot": robot})).query)
        assert query["generation"] == [says] and f"- {says}\n" in form
        assert all(f"id: {key}\n" in form for key in query if key not in ("template", "title"))


class TestTheDownload:
    @pytest.mark.asyncio
    async def test_administrators_get_the_file_by_a_signed_link_and_nobody_else(
        self, hass, monkeypatch, hass_client_no_auth, hass_access_token,
        hass_read_only_access_token, enable_custom_integrations,
    ):
        assert await async_setup_component(hass, "http", {})
        server = hass.http
        robot = await _robot(hass, monkeypatch)
        # The replay put a mock in its place, which the setup gave its views to.
        monkeypatch.setattr(hass, "http", server)
        server.register_view(lm.LastMissionView())
        client = await hass_client_no_auth()

        def _link(token: str, entry_id: str) -> str:
            refresh = hass.auth.async_validate_access_token(token)
            return async_sign_path(
                hass, lm.DOWNLOAD_URL.format(entry_id=entry_id), lm.LINK_VALID,
                refresh_token_id=refresh.id,
            )

        entry_id = robot.entry.entry_id
        assert (await client.get(_link(hass_access_token, entry_id))).status == 404
        robot.send(_mission("run", "clean"))
        answer = await client.get(_link(hass_access_token, entry_id))
        assert answer.status == 200
        assert answer.headers["Content-Disposition"].startswith(
            'attachment; filename="roomba_plus_cleaning_')
        assert _said(await answer.json()) == [_mission("run", "clean")]
        assert (await client.get(_link(hass_access_token, "gone"))).status == 404
        assert (await client.get(_link(hass_read_only_access_token, entry_id))).status == 401
        assert (await client.get(lm.DOWNLOAD_URL.format(entry_id=entry_id))).status == 401
        assert await hass.config_entries.async_unload(entry_id)


class TestTheDialog:
    @staticmethod
    async def _open(hass, robot: Replay) -> dict[str, Any]:
        menu = await hass.config_entries.options.async_init(robot.entry.entry_id)
        assert menu["menu_options"][-1] == "share_last_mission"
        return await hass.config_entries.options.async_configure(
            menu["flow_id"], {"next_step_id": "share_last_mission"},
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("options", "reason"), [
        ({}, "no_last_mission"), (OFF, "last_mission_off"),
    ])
    async def test_without_a_recording_it_says_why(
        self, hass, monkeypatch, enable_custom_integrations, options, reason,
    ):
        robot = await _robot(hass, monkeypatch, options)
        assert (await self._open(hass, robot))["reason"] == reason
        await robot.unload()

    @pytest.mark.asyncio
    async def test_the_floor_plan_is_named_before_the_download(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        import json
        from pathlib import Path

        robot = await _robot(hass, monkeypatch, {"map_rotation": "90"})
        await robot.at(10, _mission("run", "clean"))
        shown = await self._open(hass, robot)
        texts = json.loads(
            Path(f"custom_components/{DOMAIN}/strings.json").read_text(encoding="utf-8")
        )["options"]["step"]["share_last_mission"]["description"]
        page = texts.format(**shown["description_placeholders"])
        assert page.index("floor plan") < page.index("<a href=\"/api/roomba_plus/last_mission/")
        assert page.index("/api/roomba_plus/") < page.index("](https://github.com/")
        closed = await hass.config_entries.options.async_configure(shown["flow_id"], {})
        assert closed["type"] == "create_entry"
        assert robot.entry.options == {"map_rotation": "90"}
        await robot.unload()
