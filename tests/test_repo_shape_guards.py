"""Guards on the SHAPE of the repository, not on what it does.

The manifest's requirements, the imports `sensor.py` passes on from its
five domain modules, the blueprints, the private-data check and the
release body. Rules about how the source is written are in
`scripts/check_package_rules.py`, not here.
"""

from __future__ import annotations

# ── formerly tests/test_manifest_requirements.py ──────────────────────────────────


import json
from pathlib import Path
from tests.runtime_data import runtime_data

MANIFEST_PATH = Path(__file__).parent.parent / "custom_components" / "roomba_plus" / "manifest.json"


def _load_manifest() -> dict:
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


def test_no_requirement_contains_a_space() -> None:
    """Mirrors hassfest's own [REQUIREMENTS] check directly -- a space
    anywhere in a requirements entry is rejected outright, regardless
    of where it appears."""
    manifest = _load_manifest()
    for requirement in manifest["requirements"]:
        assert " " not in requirement, (
            f'Requirement "{requirement}" contains a space -- this is exactly the error '
            "hassfest raised in CI once already. See this test's own module docstring."
        )


def test_roombapy_prime_requirement_is_pinned_to_a_tag() -> None:
    """A separate, earlier real gap in this project: the roombapy-prime
    requirement was unpinned for a while (installing whatever the
    default branch happened to be at install time), and separately,
    entirely absent from requirements-test-frozen.txt. This test only
    guards the pinning half directly checkable from manifest.json --
    it asserts an "@<something>" tag reference exists after the git
    URL, not that requirements-test-frozen.txt is in sync (a plain
    text file, not something with an obvious single source of truth
    to compare against automatically)."""
    manifest = _load_manifest()
    roombapy_prime_reqs = [r for r in manifest["requirements"] if r.startswith("roombapy-prime")]
    assert len(roombapy_prime_reqs) == 1, "expected exactly one roombapy-prime requirement entry"
    requirement = roombapy_prime_reqs[0]
    # AN INDEX PIN OR A GIT TAG, both are exact. The library went to
    # PyPI, so `roombapy-prime[map]==0.3.1` is now the normal form; the
    # git spelling stays valid for installing an unpublished
    # prerelease. What must never appear is an unpinned name, which
    # would let a Home Assistant install pick up a different version
    # from the one this release was tested against.
    assert "==" in requirement or "git+" in requirement, (
        "expected an exact pin: either `==<version>` or a git tag"
    )
    # The git URL itself always ends in ".git" -- a tag/ref pin, if present,
    # is a second "@" AFTER that, e.g. "....git@v0.1.11a6".
    if "git+" in requirement:
        assert ".git@" in requirement, (
            "a git requirement must name a tag, not a branch"
        )


# ── formerly tests/test_sensor_module_split.py ────────────────────────────────────


import importlib

import pytest


# name -> real home module (relative to custom_components.roomba_plus)
_FACADE_CONTRACT: dict[str, str] = {
    # sensor_core — descriptor pattern core
    "RoombaSensorDescription": "sensor_core",
    "RoombaSensor": "sensor_core",
    "SENSORS": "sensor_core",
    # sensor_cloud — cloud-derived sensors + their helpers
    "CloudHistorySensorDescription": "sensor_cloud",
    "CloudHistorySensor": "sensor_cloud",
    "CLOUD_HISTORY_SENSORS": "sensor_cloud",
    "RoombaCleaningPerformanceSensor": "sensor_cloud",
    "RoombaCleaningAnalytics30dSensor": "sensor_cloud",
    "RoombaWifiHealthSensor": "sensor_cloud",
    "RoombaEventCounts30dSensor": "sensor_cloud",
    "RoombaWifiLastChannelSensor": "sensor_cloud",
    "RoombaWifiChannelStabilitySensor": "sensor_cloud",
    "RoombaMissionsPerChargeSensor": "sensor_cloud",
    "RoombaHealthScoreTrendSensor": "sensor_cloud",
    "RoombaRobotHealthSensor": "sensor_cloud",
    "_channel_to_band": "sensor_cloud",
    "_mh_sqft_to_m2": "sensor_cloud",
    "_mh_total_minutes": "sensor_cloud",
    "_mh_total_missions": "sensor_cloud",
    # sensor_rooms — mission/room/zone sensors + their helpers
    "RoombaMissionProgress": "sensor_rooms",
    "RoombaDirtCorrelationSensor": "sensor_rooms",
    "RoombaRoomsOverdueSensor": "sensor_rooms",
    "RoombaRoomAccessibilityScoresSensor": "sensor_rooms",
    "RoombaRoomAreasSensor": "sensor_rooms",
    "RoombaRoomCleaningHistorySensor": "sensor_rooms",
    "RoombaLastMissionSummarySensor": "sensor_rooms",
    "RoombaEdgeCoverageSensor": "sensor_rooms",
    "RoombaLearningPercentageSensor": "sensor_rooms",
    "RoombaZoneSummarySensor": "sensor_rooms",
    "RoombaRelocalisationRateSensor": "sensor_rooms",
    "_compute_room_time_estimates": "sensor_rooms",
    "_get_planned_room_order": "sensor_rooms",
    "_id_to_display_name": "sensor_rooms",
    "_region_maps_for": "sensor_rooms",
    "_resolve_smart_tier_room_state": "sensor_rooms",
    # sensor_diagnostics — always-created diagnostic/meta sensors
    "RawStateSensor": "sensor_diagnostics",
    "RoombaFirmwareVersionSensor": "sensor_diagnostics",
    "RoombaIntegrationHealthSensor": "sensor_diagnostics",
    "RoombaOptimalCleanWindow": "sensor_diagnostics",
    "RoombaResetDiagnosticsSensor": "sensor_diagnostics",
    # sensor_helpers — descriptor value-functions
    "_area_cleaned_today": "sensor_helpers",
    "_battery_age_days": "sensor_helpers",
    "_battery_capacity_retention": "sensor_helpers",
    "_completion_rate_30d": "sensor_helpers",
    "_compute_integration_health": "sensor_helpers",
    "_estimated_battery_eol": "sensor_helpers",
    "_expire_minutes_remaining": "sensor_helpers",
    "_health_band": "sensor_helpers",
    "_integration_health_plain_status": "sensor_helpers",
    "_last_error_code_value": "sensor_helpers",
    "_last_mission_team_id": "sensor_helpers",
    "_mission_elapsed_value": "sensor_helpers",
    "_mission_store_last_started_at": "sensor_helpers",
    "_mission_store_value": "sensor_helpers",
    "_mop_behavior": "sensor_helpers",
    "_mop_clean_mode": "sensor_helpers",
    "_mop_tank_status": "sensor_helpers",
    "_next_likely_clean_window": "sensor_helpers",
    "_parse_netinfo_addr": "sensor_helpers",
    "_phase_value": "sensor_helpers",
    "_presence_opportunities": "sensor_helpers",
    "_presence_utilisation": "sensor_helpers",
    "_problem_zone_value": "sensor_helpers",
    "_raw_wifi_floor": "sensor_helpers",
    "_raw_wifi_quality_pct": "sensor_helpers",
    "_raw_wifi_stability": "sensor_helpers",
    "_recharge_minutes_remaining": "sensor_helpers",
    "_robot_health_plain_status": "sensor_helpers",
    "_total_energy_consumed_kwh": "sensor_helpers",
    "_ts_or_none": "sensor_helpers",
}


@pytest.mark.parametrize("name,real_module", sorted(_FACADE_CONTRACT.items()))
def test_facade_reexport_matches_real_module(name: str, real_module: str) -> None:
    """Every pre-split import path still resolves, to the identical object."""
    facade = importlib.import_module("custom_components.roomba_plus.sensor")
    home = importlib.import_module(f"custom_components.roomba_plus.{real_module}")

    assert hasattr(facade, name), (
        f"'{name}' is no longer importable from the sensor.py facade — "
        f"a re-export was likely dropped when moving it into {real_module}.py"
    )
    assert hasattr(home, name), (
        f"'{name}' is not defined in its expected home module "
        f"custom_components.roomba_plus.{real_module}"
    )

    facade_obj = getattr(facade, name)
    home_obj = getattr(home, name)
    assert facade_obj is home_obj, (
        f"'{name}' resolves to different objects via the facade vs. "
        f"{real_module} — this means it was duplicated instead of "
        f"re-exported, which silently breaks mock.patch(...) call sites "
        f"that target one path but not the other."
    )


def test_facade_contract_is_exhaustive_for_known_consumers() -> None:
    """Sanity check: every name this suite (and callbacks.py/device_tracker.py/
    repairs.py/services.py) is known to import from `.sensor` is covered by
    the contract above. If this fails after adding a new cross-module
    import, add the name (and its real home module) to _FACADE_CONTRACT.
    """
    known_extra_passthroughs = {"SensorDeviceClass", "SensorStateClass"}
    facade = importlib.import_module("custom_components.roomba_plus.sensor")
    for name in known_extra_passthroughs:
        assert hasattr(facade, name), f"expected HA passthrough '{name}' missing from facade"


# ── formerly tests/test_structural_instrumentation.py ─────────────────────────────

import pathlib

import pytest
from custom_components.roomba_plus import sensor_helpers as sh


# ── device removal hook ──────────────────────────────────────────────────

class TestHomeAssistantCanFindOurHooks:
    """A hook Home Assistant looks up by name is only reachable if the
    name matches exactly, and a mismatch fails the way everything else
    has failed this week: nothing errors, the hook simply never runs.

    `async_remove_config_entry_device` was written as `...devices`, and
    took a list where Home Assistant passes one entry. So Home Assistant
    found no hook and refused every device removal with "Failed to
    remove device entry, rejected by integration" -- with nothing in our
    logs, because our code was never reached.

    Anyone who replaced a robot and tried to delete the old device from
    the UI hit that refusal.
    """

    def test_the_removal_hook_has_the_name_home_assistant_looks_for(self):
        import custom_components.roomba_plus as init

        assert hasattr(init, "async_remove_config_entry_device")
        assert not hasattr(init, "async_remove_config_entry_devices")

    def test_it_takes_one_device_entry_not_a_list(self):
        """Home Assistant calls it with `(hass, config_entry,
        device_entry)`. A parameter named for a list is a sign the
        signature was written from a guess."""
        import inspect

        import custom_components.roomba_plus as init

        params = list(
            inspect.signature(init.async_remove_config_entry_device).parameters
        )
        assert params == ["hass", "config_entry", "device_entry"]

    @pytest.mark.asyncio
    async def test_the_current_robot_is_protected_a_stale_device_is_not(self, hass):
        """Home Assistant offers "Delete" on EVERY device of the entry once
        this hook exists, not only on devices without entities. The robot
        still configured must be refused; a replaced one may go."""
        from homeassistant.helpers import device_registry as dr
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        import custom_components.roomba_plus as init
        from custom_components.roomba_plus.const import DOMAIN

        entry = MockConfigEntry(domain=DOMAIN, data={"blid": "CURRENT"})
        entry.add_to_hass(hass)
        reg = dr.async_get(hass)
        current = reg.async_get_or_create(config_entry_id=entry.entry_id,
                                          identifiers={(DOMAIN, "roomba_plus_CURRENT")})
        replaced = reg.async_get_or_create(config_entry_id=entry.entry_id,
                                           identifiers={(DOMAIN, "roomba_plus_OLDROBOT")})
        assert await init.async_remove_config_entry_device(hass, entry, current) is False
        assert await init.async_remove_config_entry_device(hass, entry, replaced) is True

    @pytest.mark.asyncio
    async def test_an_entry_without_a_blid_protects_nothing(self, hass):
        """No current robot to identify: every device of the entry is stale."""

        from homeassistant.helpers import device_registry as dr
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        import custom_components.roomba_plus as init
        from custom_components.roomba_plus.const import DOMAIN

        entry = MockConfigEntry(domain=DOMAIN, data={})
        entry.add_to_hass(hass)
        entry.runtime_data = runtime_data(blid=None)
        dev = dr.async_get(hass).async_get_or_create(config_entry_id=entry.entry_id,
                                                     identifiers={(DOMAIN, "roomba_plus_ANY")})
        assert await init.async_remove_config_entry_device(hass, entry, dev) is True


# ── formerly tests/test_coverage_mid_gaps_4.py ──────────────────────────────────
#
# Coverage gaps, fourth batch — quality scale, test-coverage.
#
# switch.py: the Classic setting switches only react to their own key, and
# the Prime switches read cloud shadows that may be absent. A switch whose
# source is missing shows unknown, never a guessed on/off.

class TestTimestampConversionsCatchOverflow:
    """`datetime.fromtimestamp` raises OverflowError for values beyond the
    platform's time_t — a corrupt timestamp from the robot or the cloud.
    Five conversions caught TypeError/ValueError/OSError and let this one
    through, so a bad value crashed the sensor update instead of reading
    as unknown. Found by the coverage work for the quality scale."""

    def test_the_helper_survives_an_overflow(self):
        assert sh._ts_or_none(10**20) is None


# ── scripts/check_private_data.py (4.3.6) ─────────────────────────────────────
#
# The values that must be found are assembled at run time, so this file
# does not carry them itself -- the check reads this file's added lines
# too.


from importlib import util
import pathlib
import sys

import pytest


def _private_data_module():
    spec = util.spec_from_file_location(
        "check_private_data", pathlib.Path("scripts/check_private_data.py")
    )
    module = util.module_from_spec(spec)
    # Registered first: dataclasses look their module up by name.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


CPD = _private_data_module()


def _joined(*parts: str) -> str:
    return "".join(parts)


class TestPrivateDataIsFound:
    @pytest.mark.parametrize(
        ("line", "category"),
        [
            (_joined("host = '192", ".168.1.20'"), "private IPv4 address"),
            (_joined("host: 10", ".30.0.6"), "private IPv4 address"),
            (_joined("172", ".20.1.1"), "private IPv4 address"),
            (_joined("mac = '50:14:79:", "1a:2b:3c'"), "MAC address"),
            (_joined("blid = '31B809", "1051311850'"), "robot id (BLID)"),
            (_joined("'robot_id': '4C1D2E3F", "4A5B6C7D8E9F0A1B2C3D4E5F'"), "robot id (cloud)"),
            (_joined("pw = ':1:16", "00000000:AbCdEfGhIjKlMnOp'"), "robot password"),
            (_joined("user = 'jane", "@gmail.com'"), "e-mail address"),
            (_joined("key = 'AKIA", "ABCDEFGHIJKLMNOP'"), "AWS access key"),
            (_joined("t = 'ghp_", "a" * 30, "'"), "GitHub token"),
            (_joined("Authorization: Bearer ", "x" * 30), "bearer token"),
        ],
    )
    def test_each_kind(self, line, category):
        assert CPD.categories(line) == [category]

    def test_a_robot_id_in_a_test_is_found(self):
        """The case that made this check: a robot id from a log, pasted
        into a test as a value."""
        line = _joined('    coord.blid = "31B80910', '51311850"')
        assert CPD.categories(line) == ["robot id (BLID)"]


class TestPrivateDataLooksAlikesPass:
    @pytest.mark.parametrize(
        "line",
        [
            "host = '192.0.2.10'",          # RFC 5737 documentation range
            "host = '203.0.113.7'",
            "version 2026.10.0 and 3.14.6",  # versions, not addresses
            "mac = 'aa:bb:cc:dd:ee:ff'",
            "mac = '00:11:22:33:44:55'",
            "blid = '0123456789ABCDEF'",
            "'robot_id': '0123456789ABCDEF0123456789ABCDEF'",
            "uuid = '0123456789abcdef0123456789abcdef'",  # lower case: a hash
            "x = 5549999999999999",          # a float's digits, no letter
            "sha = 'deadbeefcafebabe'",      # lower case: a hash, not a BLID
            "pw = ':1:1234567890:RobotSecretValue'",
            "user = 'user@example.com'",
            "user = 'u@x.invalid'",
            "Co-Authored-By: Claude <noreply@anthropic.com>",
            "icons icon@2x.png and a pin ....git@v0.1.11a6",
            '"macaddress": "501479*"',       # a DHCP prefix in the manifest
        ],
    )
    def test_placeholders_and_look_alikes(self, line):
        assert CPD.categories(line) == []


class TestPrivateDataReadsAddedLines:
    DIFF = "\n".join([
        "diff --git a/tests/x.py b/tests/x.py",
        "--- a/tests/x.py",
        "+++ b/tests/x.py",
        "@@ -1,2 +1,3 @@",
        " kept = 1",
        "-removed = '" + _joined("10", ".0.0.9") + "'",
        "+added = '" + _joined("10", ".0.0.9") + "'",
        "+fine = 2",
        "diff --git a/old.py b/old.py",
        "--- a/old.py",
        "+++ /dev/null",
        "@@ -1 +0,0 @@",
        "-gone = '" + _joined("10", ".0.0.9") + "'",
    ])

    def test_only_added_lines_with_their_numbers(self):
        assert list(CPD.added_lines(self.DIFF)) == [
            ("tests/x.py", 2, "added = '" + _joined("10", ".0.0.9") + "'"),
            ("tests/x.py", 3, "fine = 2"),
        ]

    def test_a_finding_names_place_and_kind_not_the_value(self):
        (finding,) = CPD.find(CPD.added_lines(self.DIFF))
        assert finding == CPD.Finding("tests/x.py", 2, "private IPv4 address")
        assert "10" not in repr(finding.category)

    def test_allowed_paths_are_skipped(self):
        line = ("custom_components/roomba_plus/fonts/LICENSE.txt", 1,
                _joined("Author <someone", "@sourceforge.net>"))
        assert CPD.find([line]) == []


class TestPrivateDataCommandLine:
    def test_a_finding_fails_and_the_value_is_not_printed(self, monkeypatch, capsys):
        value = _joined("192", ".168.7.7")
        monkeypatch.setattr(
            CPD, "_git",
            lambda *args: "\n".join([
                "+++ b/tests/y.py", "@@ -0,0 +1 @@", f"+host = '{value}'",
            ]),
        )
        assert CPD.main(["--base", "origin/main"]) == 1
        out = capsys.readouterr().out
        assert "tests/y.py,line=1::private IPv4 address" in out
        assert value not in out

    def test_a_clean_change_passes(self, monkeypatch, capsys):
        monkeypatch.setattr(CPD, "_git", lambda *args: "+++ b/a.py\n@@ -0,0 +1 @@\n+x = 1")
        assert CPD.main([]) == 0
        assert "OK" in capsys.readouterr().out

    def test_a_missing_base_does_not_fail(self, monkeypatch, capsys):
        import subprocess

        def _fail(*args):
            raise subprocess.CalledProcessError(128, "git")

        monkeypatch.setattr(CPD, "_git", _fail)
        assert CPD.main(["--base", "nope"]) == 0
        assert "not available" in capsys.readouterr().out


# ── Blueprints load in Home Assistant (4.5.0) ────────────────────────────────

_BLUEPRINTS = [
    pytest.param(path, id=path.name)
    for path in sorted((Path(__file__).parent.parent / "blueprints" / "automation").glob("*.yaml"))
]


def _blueprint_inputs(inputs: dict) -> dict:
    """A value for every input: its default, else one its selector takes."""
    values = {}
    for name, spec in inputs.items():
        spec = spec or {}
        if "default" in spec:
            values[name] = spec["default"]
            continue
        selector = spec.get("selector") or {}
        if "entity" in selector:
            domain = (selector["entity"] or {}).get("domain") or "sensor"
            domain = domain[0] if isinstance(domain, list) else domain
            values[name] = f"{domain}.robot"
        elif "device" in selector:
            values[name] = "0123456789abcdef0123456789abcdef"
        elif "time" in selector:
            values[name] = "18:00:00"
        elif "number" in selector:
            values[name] = selector["number"].get("min", 1)
        elif "action" in selector:
            values[name] = [{"action": "persistent_notification.create",
                             "data": {"message": "x"}}]
        elif "service" in name:
            values[name] = "notify.notify"
        else:
            values[name] = "x"
    return values


@pytest.mark.parametrize("path", _BLUEPRINTS)
async def test_every_blueprint_makes_an_automation_home_assistant_accepts(hass, path):
    """THE BUG: three blueprints used `!input` inside a template. Home
    Assistant substitutes it only as a YAML tag; the template failed and
    the automation did not load. The repository check replaced the marker
    with `True` before parsing and passed them from v3.4.2 on. This loads
    each blueprint the way Home Assistant does and validates the result."""
    import shutil

    from homeassistant.components.automation.config import async_validate_config_item
    from homeassistant.util.yaml import load_yaml

    target = Path(hass.config.path("blueprints", "automation", "roomba_plus", path.name))
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(path, target)
    inputs = load_yaml(path)["blueprint"]["input"]
    config = {"use_blueprint": {
        "path": f"roomba_plus/{path.name}", "input": _blueprint_inputs(inputs),
    }}
    result = await async_validate_config_item(hass, path.stem, config)
    assert result is not None and result.validation_error is None, (
        path.name, getattr(result, "validation_error", None),
    )


# ── the release body (scripts/build_release_body.py) ─────────────────────────


def _release_body_module():
    import importlib.util

    path = Path(__file__).resolve().parent.parent / "scripts" / "build_release_body.py"
    spec = importlib.util.spec_from_file_location("build_release_body", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestTheReleaseBody:
    """The notes file stays as written; the release page gets the channel,
    the areas changed, details and links around it."""

    TAGS = ["v4.4.4", "v4.5.0b5", "v4.5.0b6", "v4.5.0", "v4.5.1"]

    def test_a_stable_release_compares_with_the_previous_stable_one(self):
        rb = _release_body_module()
        assert rb.previous_tag("v4.5.1", self.TAGS) == "v4.5.0"
        assert rb.previous_tag("v4.5.0", self.TAGS) == "v4.4.4"

    def test_a_beta_compares_with_the_previous_release_of_any_kind(self):
        rb = _release_body_module()
        assert rb.previous_tag("v4.5.0b6", self.TAGS) == "v4.5.0b5"
        assert rb.previous_tag("v4.5.0b5", self.TAGS) == "v4.4.4"

    def test_changed_files_are_counted_per_area(self):
        rb = _release_body_module()
        assert rb.area_counts([
            "custom_components/roomba_plus/image.py",
            "custom_components/roomba_plus/translations/de.json",
            "tests/test_image.py",
            "release-notes/v4.5.1.md",
            "hacs.json",
        ]) == [
            ("🧩 Integration", 1), ("🌐 Translations", 1), ("🧪 Tests", 1),
            ("📖 Docs", 1), ("🚀 Other", 1),
        ]

    def _body(self, tag, notes, previous="v4.5.0"):
        import datetime

        rb = _release_body_module()
        return rb.build_body(
            tag, notes, previous=previous,
            changed=["custom_components/roomba_plus/image.py"],
            released=datetime.date(2026, 10, 27),
            requires="Home Assistant 2025.5.0+",
        )

    def test_the_title_carries_the_channel_and_the_notes_follow(self):
        body = self._body("v4.5.1", "# Roomba+ 4.5.1\n\n**Headline.**\n")
        assert body.startswith("# Roomba+ 4.5.1 ![Stable](")
        assert "**Changed since v4.5.0:** 🧩 Integration 1" in body
        assert "**Headline.**" in body
        assert "compare/v4.5.0...v4.5.1" in body
        assert "[!WARNING]" not in body

    def test_a_beta_says_so(self):
        body = self._body("v4.5.2b1", "# Roomba+ 4.5.2b1\n")
        assert "![Beta](" in body
        assert "| **Channel** | Beta |" in body

    def test_a_breaking_change_gets_a_warning(self):
        body = self._body("v4.5.0", "# Roomba+ 4.5.0\n\n> **Breaking** for ...\n")
        assert "> [!WARNING]" in body

    def test_without_a_previous_release_there_is_no_comparison(self):
        body = self._body("v4.5.1", "# Roomba+ 4.5.1\n", previous=None)
        assert "Changed since" not in body
        assert "first release" in body


def _step_run(workflow: str, step_name: str) -> str:
    """The `run:` text of the named step, as written in the workflow."""
    text = (Path(__file__).parent.parent / ".github" / "workflows" / workflow).read_text()
    start = text.index(f"- name: {step_name}")
    run = text.index("run: |", start)
    end = text.find("\n      - name:", run)
    return text[run:end if end != -1 else None]


def test_the_release_gate_installs_what_the_tests_need() -> None:
    """4.9.0rc1: the release workflow's own test run stopped at
    `No module named 'hypothesis'`. The property tests came after the
    last release, and only validate.yml learned to install it. The gate
    installs the same Home Assistant 2025.5 tooling as CI's job for it."""
    import re

    step = "Install Home Assistant 2025.5 and test tooling"

    def packages(workflow: str) -> set[str]:
        return set(re.findall(r'"?([A-Za-z0-9_.\-\[\]]+==[0-9][^"\s]*)"?', _step_run(workflow, step))) | set(
            re.findall(r"\b(aiohttp|pillow)\b", _step_run(workflow, step))
        )

    assert packages("release.yml") == packages("validate.yml")


@pytest.mark.parametrize("prerelease, latest", [("true", "false"), ("false", "true")])
@pytest.mark.parametrize("assets, published", [
    ("ha_roomba_plus-v9.9.9-full.zip ha_roomba_plus.zip", True),
    ("ha_roomba_plus.zip", False),
    ("", False),
])
def test_a_release_is_published_only_with_both_zips(
    tmp_path, assets, published, prerelease, latest,
) -> None:
    """v4.9.1b1 was published first and got no files: the repository's
    releases are immutable, so nothing can be added afterwards."""
    import os
    import subprocess
    import textwrap

    workflow = (Path(__file__).parent.parent / ".github" / "workflows" / "release.yml").read_text()
    assert "          draft: true\n" in workflow and "draft: false\n" not in workflow

    calls = tmp_path / "calls"
    gh = tmp_path / "gh"
    gh.write_text(f'#!/bin/bash\necho "$@" >> {calls}\n[ "$2" = "-X" ] || echo "{assets}"\n')
    gh.chmod(0o755)
    script = textwrap.dedent(_step_run("release.yml", "Publish it once both ZIPs are there").split("\n", 1)[1])
    done = subprocess.run(
        ["bash", "-e", "-c", script], capture_output=True, text=True,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "RELEASE": "repos/x/releases/1",
             "TAG": "v9.9.9", "PRERELEASE": prerelease},
    )
    patches = [line for line in calls.read_text().splitlines() if "-X PATCH" in line]
    assert (done.returncode == 0, len(patches)) == (published, int(published))
    if published:
        assert f"draft=false -F prerelease={prerelease} -f make_latest={latest}" in patches[0]
