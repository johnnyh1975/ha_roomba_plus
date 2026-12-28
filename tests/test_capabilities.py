"""RobotCapabilities (4.7-4): one place decides, and it decides as before.

The first class is the acceptance test of the move: for every robot
state the suite knows -- iRobot's own sample states per platform and the
hand-built ones -- `compute` gives the same answers as the functions it
replaces. A difference there is a behaviour change, not a refactor.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from roombapy_prime.auth import CLASSIC_SKU_PREFIXES, PRIME_SKU_PREFIXES

from custom_components.roomba_plus import capabilities as caps_mod
from custom_components.roomba_plus.capabilities import (
    CapabilityStore,
    Offer,
    changed_since_setup,
    clean_area_offer,
    compute,
    generation_for_sku,
    local_map_tier,
    refresh,
)
from custom_components.roomba_plus.const import (
    ROBOT_PROFILES,
    has_carpet_boost,
    has_clean_base,
    has_pose,
    has_smart_map,
    is_braava,
    is_mop,
)
from custom_components.roomba_plus.models import ConnectionType, MapCapability
from tests.test_const import STATE_600, STATE_980, STATE_I7, STATE_I7_PLUS

LOCAL = ConnectionType.LOCAL_PUSH
PRIME = ConnectionType.CLOUD_ONLY


def _known_states() -> dict[str, dict[str, Any]]:
    path = Path(__file__).parent / "fixtures" / "vendor_platform_shadows.json"
    found = {name: dict(state) for name, state in json.loads(path.read_text()).items()}
    found |= {"980": STATE_980, "i7": STATE_I7, "i7_plus": STATE_I7_PLUS, "600": STATE_600}
    found["combo"] = {**STATE_I7_PLUS, "detectedPad": "reusable", "sku": "c755020"}
    return found


def _old_map_tier(state: dict[str, Any]) -> MapCapability:
    """The setup's rule until 4.7 (`_phase_map`), with the map option on."""
    if has_pose(state) or has_smart_map(state):
        return MapCapability.SMART if has_smart_map(state) else MapCapability.EPHEMERAL
    return MapCapability.NONE


class TestItDecidesAsTheOldFunctionsDid:
    @pytest.mark.parametrize("name", sorted(_known_states()))
    def test_every_known_state(self, name):
        state = _known_states()[name]
        caps = compute(LOCAL, state, cloud=False)
        assert (caps.kind == "mop") is is_braava(state)
        assert caps.has_pad is is_mop(state)
        assert (caps.dock == "clean_base") is has_clean_base(state)
        assert caps.carpet_boost is has_carpet_boost(state)
        assert caps.pose_claimed is has_pose(state)
        assert caps.has_smart_map is has_smart_map(state)
        assert local_map_tier(caps, map_enabled=True) == _old_map_tier(state)

    def test_the_map_option_off_is_no_local_map_and_prime_has_none_locally(self):
        assert local_map_tier(compute(LOCAL, STATE_I7_PLUS, cloud=False), map_enabled=False) \
            == MapCapability.NONE
        prime = compute(PRIME, {}, cloud=True, sku="G185020")
        assert prime.map_tier == MapCapability.SMART
        assert local_map_tier(prime, map_enabled=True) == MapCapability.NONE


class TestEveryKnownSku:
    """4.7-6: Classic only for an SKU known to be Classic."""

    @pytest.mark.parametrize("prefix", sorted(CLASSIC_SKU_PREFIXES))
    def test_a_classic_prefix_is_classic(self, prefix):
        assert generation_for_sku(prefix + "0000") == "classic"

    @pytest.mark.parametrize("prefix", sorted(PRIME_SKU_PREFIXES))
    def test_a_prime_prefix_is_prime(self, prefix):
        assert generation_for_sku(prefix + "0000") == "prime"

    @pytest.mark.parametrize("sku", ["Z9X99999", "", None])
    def test_unknown_or_missing_is_prime(self, sku):
        assert generation_for_sku(sku) == "prime"

    @pytest.mark.parametrize(("sku", "family"), [
        ("R980040", "900-series"), ("i755840", "i-series"), ("j755020", "j-series"),
        ("s955840", "s9-series"), ("m613840", "Braava m6"), ("e515020", "e-series"),
        ("R675020", "600-series"),
    ])
    def test_the_profile_follows_the_family(self, sku, family):
        caps = compute(LOCAL, {"sku": sku}, cloud=False)
        assert caps.profile is not None and caps.profile.name == family
        assert set(ROBOT_PROFILES)  # the table the profile comes from

    def test_a_braava_by_sku_and_a_combo_by_its_pad(self):
        assert compute(LOCAL, {"sku": "m613840"}, cloud=False).kind == "mop"
        combo = compute(LOCAL, {"sku": "c755020", "detectedPad": "reusable"}, cloud=False)
        assert (combo.kind, combo.has_brushes, combo.has_pad) == ("combo", True, True)


class TestCleanAreaOffer:
    """One copy of the conditions, in one order: the first reason wins."""

    I7_STATE = {"cap": {"pose": 1, "pmaps": 4}, "pmaps": [{"id": "abc123"}]}
    I7 = compute(LOCAL, I7_STATE, cloud=True)
    NO_MAP = {"cap": {"pose": 1, "maps": 1}}

    def test_offered_with_a_room_list(self):
        assert clean_area_offer(self.I7, self.I7_STATE, room_list=True,
                                home_assistant_has_it=True) == Offer(True)

    def test_home_assistant_too_old_comes_first(self):
        braava = compute(LOCAL, {"sku": "m613840"}, cloud=True)
        assert clean_area_offer(braava, {}, room_list=True, home_assistant_has_it=False) \
            == Offer(False, "home_assistant_too_old")

    def test_a_braava_is_a_braava_before_anything_else(self):
        braava = compute(LOCAL, {"sku": "m613840"}, cloud=True)
        assert clean_area_offer(braava, self.NO_MAP, room_list=True,
                                home_assistant_has_it=True) == Offer(False, "braava")

    def test_a_robot_without_persistent_maps_says_so(self):
        robot = compute(LOCAL, self.NO_MAP, cloud=False)
        assert clean_area_offer(robot, self.NO_MAP, room_list=False,
                                home_assistant_has_it=True) == Offer(False, "no_persistent_map")

    def test_otherwise_there_is_no_room_data(self):
        assert clean_area_offer(self.I7, self.I7_STATE, room_list=False,
                                home_assistant_has_it=True) == Offer(False, "no_room_data")


class TestWhenItIsComputedAgain:
    #: An i-series whose maps have not arrived yet: EPHEMERAL for now.
    EARLY = {"cap": {"pose": 1, "pmaps": 4}, "cleanMissionStatus": {"phase": "charge"}}
    BASE = compute(LOCAL, EARLY, cloud=False)

    def test_a_message_without_a_signal_keeps_the_same_object(self):
        assert refresh(self.BASE, {"batPct": 50}, {**self.EARLY, "batPct": 50},
                       cloud=False) is self.BASE

    def test_a_map_that_arrives_changes_the_tier(self):
        now = refresh(self.BASE, {"pmaps": [{"x": "1"}]}, {**self.EARLY, "pmaps": [{"x": "1"}]},
                      cloud=False)
        assert now is not None and now.map_tier == MapCapability.SMART
        assert changed_since_setup(self.BASE, now) == {
            "map_tier": {"at_setup": "ephemeral", "now": "smart"},
        }

    def test_a_signal_that_changes_nothing_keeps_the_same_object(self):
        same = refresh(self.BASE, {"cap": self.EARLY["cap"]}, self.EARLY, cloud=False)
        assert same is self.BASE


class TestAChangedClassificationAcrossVersions:
    @pytest.mark.asyncio
    async def test_the_first_setup_has_nothing_to_compare(self, hass):
        store = CapabilityStore(hass, "e1")
        assert await store.async_check(None, compute(LOCAL, STATE_I7, cloud=False)) == []

    @pytest.mark.asyncio
    async def test_a_change_runs_its_migration_once(self, hass, monkeypatch, caplog):
        migration = AsyncMock()
        monkeypatch.setattr(caps_mod, "MIGRATIONS", {("kind", "vacuum", "combo"): migration})
        store = CapabilityStore(hass, "e2")
        await store.async_check(None, compute(LOCAL, {**STATE_I7_PLUS, "sku": "c755020"}, cloud=False))
        combo = compute(
            LOCAL, {**STATE_I7_PLUS, "detectedPad": "reusable", "sku": "c755020"}, cloud=False,
        )
        assert await store.async_check(None, combo) == [("kind", "vacuum", "combo")]
        assert migration.await_count == 1
        assert await CapabilityStore(hass, "e2").async_check(None, combo) == []
        assert migration.await_count == 1

    @pytest.mark.asyncio
    async def test_a_change_without_a_migration_is_logged(self, hass, caplog):
        store = CapabilityStore(hass, "e3")
        await store.async_check(None, compute(LOCAL, STATE_980, cloud=False))
        caplog.set_level(logging.INFO, logger="custom_components.roomba_plus.capabilities")
        await store.async_check(None, compute(LOCAL, STATE_I7, cloud=False))
        assert "map_tier: none -> smart" in caplog.text


class TestAnR6LeavesThe900Profile:
    """4.7: the 600s had the 900 profile, whose estCap scale is 3.73.
    What was learned on it is learned again, once."""

    _600 = {"sku": "R694020"}

    @staticmethod
    def _entry(hass):
        from types import SimpleNamespace

        from pytest_homeassistant_custom_component.common import MockConfigEntry

        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.maintenance_store import MaintenanceStore
        from custom_components.roomba_plus.robot_profile_store import RobotProfileStore

        entry = MockConfigEntry(domain=DOMAIN, title="Roomba", entry_id="r6")
        entry.add_to_hass(hass)
        maintenance, learned = MaintenanceStore(), RobotProfileStore()
        maintenance.baseline_estcap = 470.0  # 1750 / 3.73
        learned.record_estcap_observation(470.0)
        learned.record_estcap_observation(468.0)
        entry.runtime_data = SimpleNamespace(
            maintenance_store=maintenance, robot_profile_store=learned,
        )
        return entry

    @pytest.mark.asyncio
    async def test_the_baseline_on_the_900_scale_is_learned_again(self, hass):
        entry = self._entry(hass)
        changes = await CapabilityStore(hass, "r6").async_check(
            entry, compute(LOCAL, self._600, cloud=False),
        )
        assert changes == [("profile", "900-series", "600-series")]
        assert entry.runtime_data.maintenance_store.baseline_estcap is None
        assert entry.runtime_data.robot_profile_store.last_estcap_mah is None
        assert entry.runtime_data.robot_profile_store.estcap_noise_count == 0

    @pytest.mark.asyncio
    async def test_once(self, hass):
        entry = self._entry(hass)
        caps = compute(LOCAL, self._600, cloud=False)
        await CapabilityStore(hass, "r6").async_check(entry, caps)
        entry.runtime_data.maintenance_store.baseline_estcap = 1750.0
        assert await CapabilityStore(hass, "r6").async_check(entry, caps) == []
        assert entry.runtime_data.maintenance_store.baseline_estcap == 1750.0

    @pytest.mark.asyncio
    async def test_a_900_keeps_what_it_learned(self, hass):
        entry = self._entry(hass)
        await CapabilityStore(hass, "r6").async_check(
            entry, compute(LOCAL, {"sku": "R980040"}, cloud=False),
        )
        assert entry.runtime_data.maintenance_store.baseline_estcap == 470.0

    @pytest.mark.asyncio
    async def test_no_sku_yet_is_no_classification(self, hass):
        """A setup before the robot has said its SKU neither runs the
        migration nor forgets that it has run."""
        entry = self._entry(hass)
        store = CapabilityStore(hass, "r6")
        unknown, six = compute(LOCAL, {}, cloud=False), compute(LOCAL, self._600, cloud=False)
        assert await store.async_check(entry, unknown) == []
        assert entry.runtime_data.maintenance_store.baseline_estcap == 470.0
        assert await store.async_check(entry, six) == [("profile", "900-series", "600-series")]
        entry.runtime_data.maintenance_store.baseline_estcap = 1750.0
        assert await store.async_check(entry, unknown) == []
        assert await store.async_check(entry, six) == []
        assert entry.runtime_data.maintenance_store.baseline_estcap == 1750.0


class TestTheReadersDecideAsBefore:
    """The acceptance test of moving the readers (4.7-4 step 4): which
    sensors and command buttons a robot gets, and what a recorded mission
    of it is assumed to have done, for every known robot state.

    `tests/fixtures/capability_decisions.json` was written by the code
    BEFORE the move (a4255d2), so a difference here is a change of
    behaviour, not of structure. Regenerate it only with a reason.
    """

    @pytest.mark.parametrize("name", sorted(_known_states()))
    def test_the_same_entities_and_defaults(self, name):
        from custom_components.roomba_plus import button, room_times, sensor_core

        expected = json.loads(
            (Path(__file__).parent / "fixtures" / "capability_decisions.json").read_text()
        )[name]
        state = _known_states()[name]
        assert {
            "sensors": sorted(d.key for d in sensor_core.SENSORS if d.filter_fn(state)),
            "command_buttons": sorted(
                d.key for d in button.COMMAND_BUTTONS if d.filter_fn is None or d.filter_fn(state)
            ),
            "default_mode": room_times.robot_default_mode(state),
        } == expected


class TestACapabilityThatIsNotANumber:
    """@hdrelon: an i1 on firmware 2.6.0 sends `null` for a map capability."""

    def test_anything_but_a_number_reads_as_zero(self):
        from custom_components.roomba_plus.capabilities import cap_number

        assert cap_number({"pmaps": None}, "pmaps") == 0
        assert cap_number({"pmaps": True}, "pmaps") == 0
        assert cap_number({"pmaps": "1"}, "pmaps") == 0
        assert cap_number(None, "pmaps") == 0
        assert cap_number({"pmaps": 1}, "pmaps") == 1

    def test_maps_are_kept_only_on_a_number_that_says_so(self):
        from custom_components.roomba_plus.capabilities import keeps_persistent_maps

        assert keeps_persistent_maps({"pmaps": None, "maps": None}) is False
        assert keeps_persistent_maps({"pmaps": 1}) is True
        assert keeps_persistent_maps({"maps": 2}) is True
        assert keeps_persistent_maps({"maps": 1}) is False


class TestSmartScrub:
    """4.9.0, Card I23: the card offered Smart Scrub to every robot that
    mops; `cap.scrub` says which can."""

    @staticmethod
    def _prime(cap):
        from types import SimpleNamespace

        from custom_components.roomba_plus.models import ConnectionType

        shadows = {"classic": {"cap": cap}} if cap is not None else {}
        return SimpleNamespace(runtime_data=SimpleNamespace(
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_status_coordinator=SimpleNamespace(data=shadows),
        ))

    @pytest.mark.parametrize(("cap", "expected"), [
        ({"scrub": 3}, True), ({"scrub": 1}, True), ({"scrub": 0}, False),
        ({"oMode": 2}, None), (None, None),
    ])
    def test_prime_reads_cap_scrub(self, cap, expected):
        from custom_components.roomba_plus.capabilities import smart_scrub

        assert smart_scrub(self._prime(cap)) is expected

    @pytest.mark.parametrize(("cap", "levels", "key"), [
        ({"ppWetLvl": 3}, 3, "padPlate"), ({"ppWetLvl": 4}, 3, "reusable"),
        ({"ppWetLvl": 2}, 2, "reusable"), ({"ppWetLvl": 1}, 0, "reusable"),
        ({"ppWetLvl": True}, None, "reusable"), (None, None, "reusable"),
    ])
    def test_prime_pad_wetness_from_pp_wet_lvl(self, cap, levels, key):
        """Card I32: a count, and the key the app's resolvePadWetnessKey
        picks (APK_WISCHNAESSE_RECHERCHE F1, F3)."""
        from custom_components.roomba_plus.capabilities import pad_wetness_key, pad_wetness_levels

        assert pad_wetness_levels(self._prime(cap)) == levels
        assert pad_wetness_key(self._prime(cap)) == key

    def test_classic_says_nothing_until_its_cap_does(self):
        from types import SimpleNamespace

        from custom_components.roomba_plus.capabilities import smart_scrub
        from custom_components.roomba_plus.models import ConnectionType

        def entry(reported):
            roomba = SimpleNamespace(master_state={"state": {"reported": reported}})
            return SimpleNamespace(runtime_data=SimpleNamespace(
                connection_type=ConnectionType.LOCAL_PUSH, roomba=roomba,
            ))

        assert smart_scrub(entry({"cap": {"pose": 1}})) is None
        assert smart_scrub(entry({"cap": {"scrub": 2}})) is True


def _later(hass, seconds):
    """Fire the timers due `seconds` from now."""
    from datetime import timedelta

    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))


class TestASilentCleanBase:
    """After #285: a Clean Base silent at Home Assistant's start reported
    what a plain dock reports, and lost its entities (@chebedewel)."""

    SILENT = {"known": True, "pn": None, "state": None, "fwVer": None, "cap": {"evac": None}}
    ANSWERS = {"known": True, "pn": "4724349", "state": 301, "fwVer": "4.8.6"}
    ON_THE_DOCK = {"cycle": "none", "phase": "charge"}

    @pytest.mark.asyncio
    async def test_setup_remembers_a_dock_that_answered(self, hass):
        from custom_components.roomba_plus.const import CLEAN_BASE_SEEN_KEY

        await caps_mod.async_recall_clean_base(hass, "e1", {"dock": dict(self.ANSWERS)})
        silent = {"dock": dict(self.SILENT)}
        await caps_mod.async_recall_clean_base(hass, "e1", silent)
        assert silent[CLEAN_BASE_SEEN_KEY] is True
        assert compute(LOCAL, silent, cloud=False).dock == "clean_base"

    @pytest.mark.asyncio
    async def test_a_dock_that_never_answered_stays_plain(self, hass):
        """@azrael-229's plain dock (#285)."""
        silent = {"dock": dict(self.SILENT)}
        await caps_mod.async_recall_clean_base(hass, "e2", silent)
        assert compute(LOCAL, silent, cloud=False).dock == "plain"

    @pytest.mark.asyncio
    async def test_the_4_8_5_mark_is_learned_again(self, hass):
        """#286: 4.8.5 also marked a plain dock that reported a state in
        the 300s, and its marks cannot be told apart. A silent dock with
        only that mark is plain until it answers again."""
        store = CapabilityStore(hass, "e4")
        await store._store.async_save({"clean_base_seen": "1"})
        silent = {"dock": dict(self.SILENT)}
        await caps_mod.async_recall_clean_base(hass, "e4", silent)
        assert compute(LOCAL, silent, cloud=False).dock == "plain"

    @staticmethod
    def _entry(hass, reported):
        from types import SimpleNamespace

        at_setup = compute(LOCAL, reported, cloud=False)
        data = SimpleNamespace(
            roomba=SimpleNamespace(master_state={"state": {"reported": reported}}),
            capabilities=at_setup, capabilities_at_setup=at_setup,
        )
        return SimpleNamespace(
            entry_id="e3", title="Robot", data={}, runtime_data=data,
            async_create_task=lambda h, coro, name: h.async_create_task(coro),
            async_on_unload=lambda _cancel: None,
        )

    @pytest.mark.asyncio
    async def test_a_dock_that_answers_after_setup_reloads_once(self, hass, monkeypatch):
        reload = []
        monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reload.append)
        reported = {"dock": dict(self.SILENT), "cleanMissionStatus": self.ON_THE_DOCK}
        entry = self._entry(hass, reported)
        listener = caps_mod.make_classic_listener(entry, hass)
        reported["dock"] = dict(self.ANSWERS)
        listener({"state": {"reported": {"dock": self.ANSWERS}}})
        reported["dock"] = dict(self.SILENT)
        listener({"state": {"reported": {"dock": self.SILENT}}})
        reported["dock"] = dict(self.ANSWERS)
        listener({"state": {"reported": {"dock": self.ANSWERS}}})
        await hass.async_block_till_done()
        assert reload == []
        _later(hass, caps_mod.CLEAN_BASE_RELOAD_QUIET_SEC + 1)
        await hass.async_block_till_done()
        assert reload == ["e3"]
        # The old connection, still delivering until it is closed, starts
        # no second reload (review of 4.8.7).
        listener({"state": {"reported": {"dock": self.ANSWERS}}})
        _later(hass, 2 * caps_mod.CLEAN_BASE_RELOAD_QUIET_SEC + 2)
        await hass.async_block_till_done()
        assert reload == ["e3"]
        assert entry.runtime_data.capabilities.dock == "clean_base"
        assert await CapabilityStore(hass, "e3").async_clean_base_seen()

    @pytest.mark.asyncio
    async def test_an_entry_set_up_with_its_clean_base_does_not_reload(self, hass, monkeypatch):
        """Its entities are there already: a reload would only drop the
        connection and the running mission state for nothing."""
        reload = []
        monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reload.append)
        reported = {"dock": dict(self.ANSWERS), "cleanMissionStatus": self.ON_THE_DOCK}
        listener = caps_mod.make_classic_listener(self._entry(hass, reported), hass)
        listener({"state": {"reported": {"dock": self.ANSWERS}}})
        _later(hass, 2 * caps_mod.CLEAN_BASE_RELOAD_QUIET_SEC)
        await hass.async_block_till_done()
        assert reload == []

    @pytest.mark.asyncio
    async def test_a_mission_restarts_the_wait(self, hass, monkeypatch):
        reload = []
        monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reload.append)
        reported = {"dock": dict(self.SILENT), "cleanMissionStatus": self.ON_THE_DOCK}
        listener = caps_mod.make_classic_listener(self._entry(hass, reported), hass)
        reported["dock"] = dict(self.ANSWERS)
        listener({"state": {"reported": {"dock": self.ANSWERS}}})
        _later(hass, caps_mod.CLEAN_BASE_RELOAD_QUIET_SEC - 60)
        reported["cleanMissionStatus"] = {"cycle": "clean", "phase": "run"}
        listener({"state": {"reported": {"cleanMissionStatus": reported["cleanMissionStatus"]}}})
        _later(hass, caps_mod.CLEAN_BASE_RELOAD_QUIET_SEC + 1)
        await hass.async_block_till_done()
        assert reload == []
        reported["cleanMissionStatus"] = {"cycle": "none", "phase": "charge"}
        listener({"state": {"reported": {"cleanMissionStatus": reported["cleanMissionStatus"]}}})
        _later(hass, 2 * caps_mod.CLEAN_BASE_RELOAD_QUIET_SEC + 2)
        await hass.async_block_till_done()
        assert reload == ["e3"]

    @pytest.mark.asyncio
    async def test_the_wait_starts_on_the_dock(self, hass, monkeypatch):
        """A robot that reports no mission on its way home: the cloud
        catch-up starts when it docks at the latest, so the wait starts
        there too (review of 4.8.7)."""
        reload = []
        monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reload.append)
        home = {"cycle": "none", "phase": "hmPostMsn"}
        reported = {"dock": dict(self.SILENT), "cleanMissionStatus": home}
        listener = caps_mod.make_classic_listener(self._entry(hass, reported), hass)
        reported["dock"] = dict(self.ANSWERS)
        listener({"state": {"reported": {"dock": self.ANSWERS}}})
        _later(hass, caps_mod.CLEAN_BASE_RELOAD_QUIET_SEC + 1)
        await hass.async_block_till_done()
        assert reload == []
        reported["cleanMissionStatus"] = self.ON_THE_DOCK
        listener({"state": {"reported": {"cleanMissionStatus": self.ON_THE_DOCK}}})
        _later(hass, 2 * caps_mod.CLEAN_BASE_RELOAD_QUIET_SEC + 2)
        await hass.async_block_till_done()
        assert reload == ["e3"]

    @pytest.mark.asyncio
    async def test_a_map_reported_late_every_time_reloads_once(self, hass, monkeypatch):
        """4.9.2: after the reload the robot reports it late again; it
        would be reloaded every 15 minutes."""
        reload = []
        monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reload.append)
        later = 0.0
        for _start in range(3):
            reported = {"cap": {"pmaps": 6}, "cleanMissionStatus": self.ON_THE_DOCK}
            entry = self._entry(hass, reported)
            entry.options = {}
            listener = caps_mod.make_classic_listener(entry, hass)
            reported["pmaps"] = [{"MAP-A": "260918T160000"}]
            listener({"state": {"reported": {"pmaps": reported["pmaps"]}}})
            later += caps_mod.CLEAN_BASE_RELOAD_QUIET_SEC + 1
            _later(hass, later)
            await hass.async_block_till_done()
        assert reload == ["e3"]

    @pytest.mark.asyncio
    async def test_no_reload_when_setup_had_the_clean_base(self, hass, monkeypatch):
        reload = []
        monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reload.append)
        reported = {"dock": dict(self.ANSWERS)}
        listener = caps_mod.make_classic_listener(self._entry(hass, reported), hass)
        listener({"state": {"reported": {"dock": self.ANSWERS}}})
        await hass.async_block_till_done()
        assert reload == []


class TestRecordedDocks:
    """Two recordings from #286, played through the real setup.

    @azeiop's i7 on a plain dock reports `dock.state: 300` each time it
    leaves, with firmware and part number empty: 4.8.4 took the 300 for a
    Clean Base, and 4.8.5 remembered it. @msva17's Clean Base reports a
    firmware version or a part number in every message, `unknown` at
    times, never empty."""

    @staticmethod
    def _recording(name):
        from pathlib import Path

        path = Path(__file__).parent / "fixtures" / "recordings" / name
        return json.loads(path.read_text(encoding="utf-8"))

    async def _played(self, hass, monkeypatch, name):
        from tests.replay import Replay

        reload = []
        monkeypatch.setattr(hass.config_entries, "async_schedule_reload", reload.append)
        replay = Replay(hass, monkeypatch)
        entry = await replay.setup_from(self._recording(name))
        seen = [entry.runtime_data.capabilities.dock]
        for message in self._recording(name)["messages"]:
            await replay.at(float(message["t"]), message["reported"])
            seen.append(entry.runtime_data.capabilities.dock)
        remembered = await CapabilityStore(hass, entry.entry_id).async_clean_base_seen()
        await replay.unload()
        return set(seen), remembered, reload

    @pytest.mark.asyncio
    async def test_a_plain_dock_leaving_at_300_stays_plain(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        seen, remembered, reload = await self._played(
            hass, monkeypatch, "classic_i7_plain_dock_recharge_bin_full.json")
        assert seen == {"plain"}
        assert remembered is False
        assert reload == []

    @pytest.mark.asyncio
    async def test_a_clean_base_stays_one_through_its_mission(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        seen, remembered, reload = await self._played(
            hass, monkeypatch, "classic_j7_clean_base_recharge_evac.json")
        assert seen == {"clean_base"}
        assert remembered is True
        assert reload == []

    @pytest.mark.asyncio
    async def test_a_silent_clean_base_reloads_after_the_mission(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        """@chebedewel's J7+: the Clean Base is silent at setup and answers
        when the robot docks to empty its bin, before the mission is
        reported finished. 4.8.5 reloaded there, set the entry up again on
        the running mission and reported it as started twice; a reload at
        the first message without a cycle lost the mission's end (review
        of 4.8.7). The reload is real, and Home Assistant's timers run on
        the recording's time in steps of 15 s: one start, one end, one
        record, then the Clean Base."""
        from datetime import timedelta

        from homeassistant.util import dt as dt_util
        from pytest_homeassistant_custom_component.common import async_fire_time_changed

        from custom_components.roomba_plus.const import (
            EVENT_MISSION_COMPLETED,
            EVENT_MISSION_STARTED,
        )
        from tests.replay import Replay

        fired = []
        for event in (EVENT_MISSION_STARTED, EVENT_MISSION_COMPLETED):
            hass.bus.async_listen(event, lambda e: fired.append(e.event_type))
        recording = self._recording("classic_j7_clean_base_rooms_evac.json")
        replay = Replay(hass, monkeypatch)
        entry = await replay.setup_from(recording)
        assert entry.runtime_data.capabilities_at_setup.dock == "plain"
        start, now = dt_util.utcnow(), 0.0

        async def _until(seconds):
            nonlocal now
            while now < seconds:
                now = min(now + 15, seconds)
                replay.clock.move_to(now)
                freezer.move_to(start + timedelta(seconds=now))
                async_fire_time_changed(hass)
                await hass.async_block_till_done()

        for message in recording["messages"]:
            await _until(float(message["t"]))
            await replay.at(float(message["t"]), message["reported"])
        await _until(now + caps_mod.CLEAN_BASE_RELOAD_QUIET_SEC)
        assert fired == [EVENT_MISSION_STARTED, EVENT_MISSION_COMPLETED]
        assert entry.runtime_data.capabilities_at_setup.dock == "clean_base"
        assert len(entry.runtime_data.mission_store.records) == 1
        await replay.unload()

    def test_the_reload_waits_out_the_cloud_catch_up(self):
        from custom_components.roomba_plus.callbacks import (
            CLOUD_CATCHUP_FIRST_DELAY_SEC,
            CLOUD_CATCHUP_SECOND_DELAY_SEC,
        )

        assert caps_mod.CLEAN_BASE_RELOAD_QUIET_SEC > (
            CLOUD_CATCHUP_FIRST_DELAY_SEC + CLOUD_CATCHUP_SECOND_DELAY_SEC
        )
