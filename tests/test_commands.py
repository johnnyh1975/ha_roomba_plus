"""commands.py: one place builds every start and region command (4.7-5).

`tests/fixtures/command_payloads.json` was written by the code BEFORE
the command building moved into `commands.py`: every path that sends a
start or region command, driven by `tests/command_matrix.py` with the
same inputs. After the move each path must send the same, except where
`DECIDED` names a change on purpose (claude/KONZEPT_4_7_BEFEHLSBAU.md,
E2-E7), with the value it sends now.

To write the fixture again (only on purpose):
    ROOMBA_PLUS_WRITE_COMMAND_FIXTURE=1 pytest tests/test_commands.py
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

import pytest

from tests.command_matrix import record_all

FIXTURE = Path(__file__).parent / "fixtures" / "command_payloads.json"

def _regions(sent: Any) -> list[dict[str, Any]]:
    """The regions of every command in one recorded case."""
    out: list[dict[str, Any]] = []
    for command in sent if isinstance(sent, list) else []:
        body = command[1] if isinstance(command, list) else command
        if isinstance(body, dict):
            out += body.get("regions") or []
    return out


def _bodies(sent: Any) -> list[dict[str, Any]]:
    return [
        c[1] for c in (sent if isinstance(sent, list) else [])
        if isinstance(c, list) and isinstance(c[1], dict)
    ]


def _decided(key: str, before: Any) -> Any:
    """What `key` sends after 4.7-5, given what it sent before: the
    decisions of claude/KONZEPT_4_7_BEFEHLSBAU.md, one rule each."""
    after = copy.deepcopy(before)
    path, *_rest = key.split("/")
    parts = key.split("/")
    # E2: no map version found means no key, never an empty one.
    if path in ("C1.clean_rooms", "C6.send_command"):
        for body in _bodies(after):
            if body.get("user_pmapv_id") in ("", None):
                body.pop("user_pmapv_id", None)
    # E7: send_command with regions and no map is refused; it went out
    # with "pmap_id": null, which starts a whole-house clean.
    if path == "C6.send_command" and parts[1] == "regions_without_map" and parts[2] == "none":
        return "refused: ServiceValidationError"
    # E1: no change -- HA areas keep one pass, auto off (v2.6.5).
    # Room schedules (4.9.3): an explicit per-region pass turns noAutoPasses
    # on for that region. Off (the robot cleaning by room size) the robot
    # picks the passes itself and ignores twoPass, so a chosen one or two
    # passes silently stayed automatic when the robot's own passes were
    # automatic. two_pass_per_room gives every region an explicit pass.
    if path == "C1.clean_rooms" and parts[1] == "two_pass_per_room":
        for region in _regions(after):
            region["params"]["noAutoPasses"] = True
    # E3: the Smart Map zone button sends the select's mode.
    if path == "C3.zone_button" and key.endswith("select_mop"):
        for region in _regions(after):
            region["params"]["operatingMode"] = 4
    # E6: Prime reads the mode as Classic does: one value for every room,
    # and the select for a room the caller left open.
    if path == "P1.region_command" and parts[1] in ("mode_for_all", "mode_per_room"):
        for region in _regions(after) or [
            r for c in after for r in (c.get("regions") or [])
        ]:
            if "params" not in region and (parts[1] == "mode_for_all" or key.endswith("select_mop")):
                region["params"] = {"operatingMode": 4}
    # Review of 4.9.0b5, C3: a region that only mops carries no suction
    # level, the caller's as little as the select's.
    if path == "P1.region_command":
        for region in [r for c in after for r in (c.get("regions") or [])]:
            params = region.get("params") or {}
            if params.get("operatingMode") == 4:
                params.pop("suctionLevel", None)
    return after


@pytest.mark.asyncio
async def test_every_path_sends_what_it_sent_before_or_what_was_decided(hass, monkeypatch):
    recorded = await record_all(hass, monkeypatch)
    if os.environ.get("ROOMBA_PLUS_WRITE_COMMAND_FIXTURE"):
        FIXTURE.write_text(json.dumps(recorded, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    before = json.loads(FIXTURE.read_text(encoding="utf-8"))
    expected = {key: _decided(key, value) for key, value in before.items()}
    assert sorted(recorded) == sorted(expected)
    changed = {k: (expected[k], recorded[k]) for k in expected if expected[k] != recorded[k]}
    assert changed == {}


# ── The builders themselves ──────────────────────────────────────────────

from custom_components.roomba_plus import commands  # noqa: E402


class TestRegionModes:
    def test_the_callers_mode_for_a_region_wins_over_the_select(self):
        assert commands.region_modes(2, [2, None], selected=4) == [2, 4]

    def test_one_value_is_every_regions(self):
        """#254: `[mode]` from the service mopped the first room only."""
        assert commands.region_modes(3, [4], selected=None) == [4, 4, 4]

    def test_without_the_caller_the_select_and_without_both_the_robot(self):
        assert commands.region_modes(2, None, selected=4) == [4, 4]
        assert commands.region_modes(2, None, selected=None) == [None, None]


class TestRegionSuction:
    """4.8-13 (#279): the select's level goes with the start, as the app
    sends it; the caller's per room wins, a mop-only room gets none."""

    def test_the_select_fills_what_the_caller_left(self):
        assert commands.region_suction(3, [4], [2, 2, 2], chosen=2) == [4, 2, 2]

    def test_a_region_that_only_mops_carries_none(self):
        assert commands.region_suction(2, None, [4, 32], chosen=3) == [None, 3]

    def test_nothing_chosen_and_nothing_given_is_none(self):
        assert commands.region_suction(2, None, [2, 2], chosen=None) is None
        assert commands.region_suction(1, None, [4], chosen=3) is None

    def test_a_room_that_only_mops_gets_no_level_from_the_caller_either(self):
        """Review of 4.9.0b5, C3: `suction_level` for a whole run."""
        assert commands.region_suction(2, [3, 3], [4, 2], chosen=None) == [None, 3]

    def test_the_pick_at_the_top_unless_every_room_only_mops(self):
        """F12: the app puts its global level at the top of params."""
        assert commands.top_suction([2, 4], 3) == 3
        assert commands.top_suction([4, 4], 3) is None
        assert commands.top_suction([2], None) is None


class TestClassicRegionStart:
    def _start(self, regions, **kw):
        args = dict(
            pmap_id="MAP-A", version="V1", ordered=True,
            robot_two_pass=False, robot_no_auto_passes=False, selected_mode=None,
        )
        args.update(kw)
        return commands.classic_region_start(regions, **args)

    def test_a_pure_zone_command_carries_no_version(self):
        """Field logs (2.7.0): a version on a zone-only command is error 224."""
        assert "user_pmapv_id" not in self._start([("7", "zid")])
        assert self._start([("1", "rid"), ("7", "zid")])["user_pmapv_id"] == "V1"

    def test_no_version_is_no_key_never_an_empty_one(self):
        """E2: clean_rooms sent `"user_pmapv_id": ""`."""
        assert "user_pmapv_id" not in self._start([("1", "rid")], version="")
        assert "user_pmapv_id" not in self._start([("1", "rid")], version=None)

    def test_the_zone_button_sends_no_version(self):
        assert "user_pmapv_id" not in self._start([("1", "rid")], send_version=False)

    def test_optional_fields_go_only_when_named(self):
        region = self._start([("1", "rid")])["regions"][0]
        assert region["params"] == {"noAutoPasses": False, "twoPass": False}
        region = self._start(
            [("1", "rid")], operating_mode=[4], smart_scrub=[False], pad_wetness=[3],
        )["regions"][0]
        assert region["params"]["operatingMode"] == 4
        assert region["params"]["swScrub"] == 0
        assert region["params"]["padWetness"] == {"disposable": 3, "reusable": 3}

    def test_gentle_mode_per_region(self):
        """Gentle mode is the per-region `gentleMode` field: 1 on, 0 off
        (like swScrub), and absent for a room that did not set it."""
        regions = self._start(
            [("1", "rid"), ("2", "rid"), ("3", "rid")], gentle=[True, False, None],
        )["regions"]
        assert regions[0]["params"]["gentleMode"] == 1
        assert regions[1]["params"]["gentleMode"] == 0
        assert "gentleMode" not in regions[2]["params"]

    def test_passes_are_the_callers_else_the_robots(self):
        regions = self._start(
            [("1", "rid"), ("2", "rid")], robot_two_pass=True, robot_no_auto_passes=True,
            two_pass=[False],
        )["regions"]
        assert [r["params"]["twoPass"] for r in regions] == [False, True]
        assert all(r["params"]["noAutoPasses"] is True for r in regions)

    def test_an_explicit_pass_turns_noautopasses_on_for_that_region(self):
        """A chosen "one pass" or "two passes" only takes with noAutoPasses
        on; off (the robot cleaning by room size) the robot ignores twoPass.
        So an explicit pass turns it on, even when the robot's own setting is
        automatic -- otherwise "one pass" silently stayed automatic. A region
        with no explicit pass keeps the robot's setting."""
        regions = self._start(
            [("1", "rid"), ("2", "rid"), ("3", "rid")],
            robot_two_pass=False, robot_no_auto_passes=False,
            two_pass=[False, True, None],
        )["regions"]
        assert [r["params"]["noAutoPasses"] for r in regions] == [True, True, False]
        assert [r["params"]["twoPass"] for r in regions] == [False, True, False]

    def test_unordered(self):
        assert self._start([("1", "rid")], ordered=False)["ordered"] == 0


def test_a_whole_house_start_carries_the_mode_or_nothing():
    assert commands.classic_mode_start(4) == {"params": {"operatingMode": 4}}
    assert commands.classic_mode_start(None) is None


class TestWithFreshVersion:
    def test_a_fresh_version_wins(self):
        params = {"pmap_id": "A", "user_pmapv_id": "old"}
        assert commands.with_fresh_version(params, "new") is True
        assert params["user_pmapv_id"] == "new"

    def test_a_saved_version_stays_and_is_reported(self):
        params = {"pmap_id": "A", "user_pmapv_id": "old"}
        assert commands.with_fresh_version(params, None) is False
        assert params["user_pmapv_id"] == "old"

    def test_an_empty_or_missing_version_goes(self):
        for params in ({"pmap_id": "A", "user_pmapv_id": None}, {"pmap_id": "A"}):
            assert commands.with_fresh_version(params, None) is True
            assert "user_pmapv_id" not in params


class TestPrimeRegionStart:
    def test_a_prefixed_id_is_a_zone_and_a_bare_one_a_room(self):
        command = commands.prime_region_start(
            ["zid_7", "3"], blid="B", p2map_id="MAP-A", ordered=True,
        ).to_json()
        assert [(r["region_id"], r["type"]) for r in command["regions"]] == [("7", "zid"), ("3", "rid")]

    def test_the_wire_names_and_the_initiator(self):
        """Without `initiator` the robot acknowledges and ignores it; the
        dataclass field `map_id` goes out as `p2map_id`."""
        command = commands.prime_region_start(
            ["3"], blid="B", p2map_id="MAP-A", ordered=False,
        ).to_json()
        assert command["initiator"] == "rmtApp"
        assert command["p2map_id"] == "MAP-A"
        assert command["ordered"] == 0
        assert "params" not in command["regions"][0]

    def test_region_params_only_when_set(self):
        assert commands.prime_region_params(
            0, mode=None, two_pass=None, suction_level=None, smart_scrub=None,
        ) is None
        params = commands.prime_region_params(
            0, mode=2, two_pass=[True], suction_level=[3], smart_scrub=[True],
        ).to_json()
        assert params == {"operatingMode": 2, "twoPass": True, "suctionLevel": 3, "swScrub": 1}


# ── The rule that keeps building here ────────────────────────────────────


def _parity():
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "_parity", Path(__file__).parents[1] / "scripts" / "check_command_path_parity.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_payload_built_outside_commands_is_reported(tmp_path):
    (tmp_path / "somewhere.py").write_text(
        "async def start(robot):\n"
        "    await robot.send_command('start', {'regions': []})\n"
        "    cmd = RoutineCommand(regions=[])\n"
        "    return {'region_id': '1', 'type': 'rid'}\n",
        encoding="utf-8",
    )
    found = "\n".join(_parity().building_outside_commands(tmp_path))
    assert "somewhere.py::start" in found
    for rule in ("start payload", "RoutineCommand", "region dict"):
        assert rule in found, rule


def test_every_accepted_place_names_its_reason():
    for where, reason in _parity().BUILD_ACCEPTED.items():
        assert len(reason) > 20, where


class TestTheTopWetness:
    """Card I32: the wetness at the top of a start is the one level every
    region that may mop shares (APK_WISCHNAESSE_RECHERCHE)."""

    def test_one_shared_level_goes_on_top(self):
        from custom_components.roomba_plus.commands import top_pad_wetness

        assert top_pad_wetness([32, 2, 4], [2, None, 2]) == 2

    def test_a_mopping_room_without_a_level_shares_none(self):
        """Independent review 8.12.: [2, None] put 2 at the top, which
        reached the room left at the robot's own setting."""
        from custom_components.roomba_plus.commands import top_pad_wetness

        assert top_pad_wetness([32, 32], [2, None]) is None
        assert top_pad_wetness([32, 32], [2, 3]) is None


class TestTheWetnessPerRoom:
    """4.9.0b3: the select's pick fills the rooms that mop."""

    def test_the_caller_wins_and_a_vacuum_only_room_gets_none(self):
        from custom_components.roomba_plus.commands import region_wetness

        assert region_wetness(3, [3, None, None], [32, 32, 2], 2) == [3, 2, None]

    def test_nothing_is_none(self):
        from custom_components.roomba_plus.commands import region_wetness

        assert region_wetness(2, None, [32, 32], None) is None
        assert region_wetness(1, None, [2], 2) is None
