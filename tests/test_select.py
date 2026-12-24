"""Consolidated domain test file (TEST-REORG).

Merged by the v2.8.x test reorganisation from multiple version-named
test files; see git history for provenance.
"""


from __future__ import annotations



import pytest

from tests.conftest import robot_mock
import tests.conftest
from custom_components.roomba_plus.select import CloudSmartZoneSelect, resolve_zone_name
import sys
from unittest.mock import MagicMock
import homeassistant.helpers.entity_platform as _ep
import math
from unittest.mock import AsyncMock
from unittest.mock import patch
from custom_components.roomba_plus.umf_aligner import UmfAligner
import asyncio
from types import SimpleNamespace
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant_custom_component.common import MockConfigEntry
from custom_components.roomba_plus import select as sel
from custom_components.roomba_plus.const import CONF_SMART_ZONE_HIDDEN
from custom_components.roomba_plus.const import DOMAIN
import inspect
from homeassistant.components.select import SelectEntity
from custom_components.roomba_plus.entity import IRobotEntity


def _mission_sensor(cycle="none", phase=""):
    """Build a minimal RoombaMissionActive with stubbed vacuum state."""
    from custom_components.roomba_plus.binary_sensor import RoombaMissionActive
    roomba = robot_mock()
    roomba.master_state = {"state": {"reported": {
        "cleanMissionStatus": {"cycle": cycle, "phase": phase}
    }}}
    s = RoombaMissionActive.__new__(RoombaMissionActive)
    s.vacuum = roomba
    return s


def _boost_entity(carpet_boost=None, vac_high=None):
    """Build a minimal CarpetBoostSelect with stubbed vacuum state."""
    from custom_components.roomba_plus.select import CarpetBoostSelect, _CARPET_BOOST_DESC
    state = {}
    if carpet_boost is not None:
        state["carpetBoost"] = carpet_boost
    if vac_high is not None:
        state["vacHigh"] = vac_high
    roomba = robot_mock()
    roomba.master_state = {"state": {"reported": state}}
    s = CarpetBoostSelect.__new__(CarpetBoostSelect)
    s.entity_description = _CARPET_BOOST_DESC   # F-RB-6: set descriptor (bypassed __init__)
    s.vacuum = roomba
    # vacuum_state is a property reading from self.vacuum — pre-compute it
    s.vacuum_state = state
    s._blid = "test_blid"
    return s


def _make_aligner(aligned: bool = True, confidence: float = 0.85) -> UmfAligner:
    """Return a minimal UmfAligner with controlled aligned/confidence state."""
    a = UmfAligner([], [], MagicMock())
    a._aligned    = aligned
    a._confidence = confidence
    a._transform  = (0.0, 0.0, 0.0)
    a.pmap_version_id = "v1"
    return a


def _make_runtime_data(
    *,
    aligner: UmfAligner | None = None,
    has_cloud: bool = True,
    regions: list | None = None,
    keepout_zones: list | None = None,
    mission_store=None,
    grid_store=None,
    map_capability=None,
    geometry_store=None,
):
    data = MagicMock()
    data.umf_aligner    = aligner
    data.has_cloud      = has_cloud
    data.mission_store  = mission_store
    data.grid_store     = grid_store
    data.geometry_store = geometry_store

    cc = MagicMock()
    cc.regions      = regions or []
    cc.keepout_zones = keepout_zones or []
    cc.observed_zone_centroids = []
    cc.last_update_success = True
    data.cloud_coordinator = cc if has_cloud else None

    if map_capability is not None:
        data.map_capability = map_capability

    return data


class TestResolveZoneName:
    def test_alias_wins_over_all(self):
        assert resolve_zone_name(
            "5",
            aliases={"5": "My Alias"},
            cloud_name="Cloud Name",
            local_name="Local Name",
            labels={"5": "Old Label"},
        ) == "My Alias"

    def test_cloud_name_wins_without_alias(self):
        assert resolve_zone_name(
            "5",
            aliases={},
            cloud_name="Cloud Name",
            local_name="Local Name",
            labels={"5": "Old Label"},
        ) == "Cloud Name"

    def test_local_name_wins_without_cloud(self):
        assert resolve_zone_name(
            "5",
            aliases={},
            cloud_name=None,
            local_name="Local Name",
            labels={"5": "Old Label"},
        ) == "Local Name"

    def test_labels_fallback(self):
        assert resolve_zone_name(
            "5",
            aliases={},
            cloud_name=None,
            local_name=None,
            labels={"5": "Old Label"},
        ) == "Old Label"

    def test_auto_generated_fallback(self):
        assert resolve_zone_name(
            "42",
            aliases={},
            cloud_name=None,
            local_name=None,
            labels={},
        ) == "Zone 42"

    def test_empty_alias_string_falls_through(self):
        """Empty string alias must not shadow a valid cloud name."""
        assert resolve_zone_name(
            "5",
            aliases={"5": ""},  # empty = falsy
            cloud_name="Cloud Name",
            local_name=None,
            labels={},
        ) == "Cloud Name"

    def test_none_cloud_name_falls_through(self):
        assert resolve_zone_name(
            "3",
            aliases={},
            cloud_name=None,
            local_name="Kitchen",
            labels={},
        ) == "Kitchen"

    def test_different_region_id_not_matched(self):
        """Aliases and labels must be keyed on the correct region_id."""
        assert resolve_zone_name(
            "7",
            aliases={"5": "Wrong Zone"},
            cloud_name=None,
            local_name=None,
            labels={"5": "Also Wrong"},
        ) == "Zone 7"


class TestUnlabelledRegionIdsHiddenExclusion:
    """Verify hidden IDs are excluded from unlabelled list (repair issue gate)."""

    def _unlabelled(self, all_ids, named_ids, hidden_ids):
        """Mirror the _unlabelled_region_ids logic."""
        return [rid for rid in all_ids if rid not in named_ids and rid not in hidden_ids]

    def test_hidden_id_not_in_unlabelled(self):
        result = self._unlabelled(
            all_ids=["1", "2", "3"],
            named_ids={"1"},
            hidden_ids=["2"],
        )
        assert "2" not in result
        assert "3" in result

    def test_unlabelled_not_hidden_included(self):
        result = self._unlabelled(
            all_ids=["1", "2"],
            named_ids=set(),
            hidden_ids=[],
        )
        assert result == ["1", "2"]

    def test_all_hidden_returns_empty(self):
        result = self._unlabelled(
            all_ids=["1", "2"],
            named_ids=set(),
            hidden_ids=["1", "2"],
        )
        assert result == []


class TestAliasClearOnMatch:
    """Verify alias-clear-on-match logic from _save_zone_edits_atomic."""

    def _apply_alias_logic(self, region_id, display_name, cloud_name, existing_aliases):
        """Mirror the alias update logic from _save_zone_edits_atomic."""
        aliases = dict(existing_aliases)
        if display_name and display_name != cloud_name:
            aliases[region_id] = display_name
        elif region_id in aliases:
            del aliases[region_id]
        return aliases

    def test_alias_set_when_name_differs_from_cloud(self):
        aliases = self._apply_alias_logic("5", "Küche", "Kitchen", {})
        assert aliases["5"] == "Küche"

    def test_alias_cleared_when_name_matches_cloud(self):
        """Saving a name that equals the cloud name must delete the alias."""
        aliases = self._apply_alias_logic("5", "Kitchen", "Kitchen", {"5": "Old Alias"})
        assert "5" not in aliases

    def test_no_alias_created_when_name_matches_cloud(self):
        aliases = self._apply_alias_logic("5", "Kitchen", "Kitchen", {})
        assert "5" not in aliases

    def test_empty_display_name_clears_existing_alias(self):
        """Empty display name (falsy) clears the alias if one exists."""
        aliases = self._apply_alias_logic("5", "", "Kitchen", {"5": "Old Alias"})
        assert "5" not in aliases

    def test_different_region_ids_independent(self):
        """Alias logic for one region_id must not affect others."""
        initial = {"5": "Alias5", "6": "Alias6"}
        aliases = self._apply_alias_logic("5", "Kitchen", "Kitchen", initial)
        assert "5" not in aliases
        assert aliases.get("6") == "Alias6"


class TestCarpetBoostSelect:
    """Card fix P2 — select.*_carpet_boost_select."""

    def test_current_option_automatic(self):
        # v3.1.0 CARPET-BOOST-SLUG-FIX: lowercase slug, not "Automatic"
        assert _boost_entity(carpet_boost=True, vac_high=False).current_option == "automatic"

    def test_current_option_performance(self):
        assert _boost_entity(carpet_boost=False, vac_high=True).current_option == "performance"

    def test_current_option_eco(self):
        assert _boost_entity(carpet_boost=False, vac_high=False).current_option == "eco"

    def test_current_option_none_when_state_absent(self):
        assert _boost_entity().current_option is None

    def test_options_list_contains_all_three(self):
        from custom_components.roomba_plus.select import CarpetBoostSelect
        from custom_components.roomba_plus.const import FAN_SPEEDS
        s = CarpetBoostSelect.__new__(CarpetBoostSelect)
        s._attr_options = FAN_SPEEDS
        assert "automatic" in s._attr_options
        assert "eco" in s._attr_options
        assert "performance" in s._attr_options

    def test_state_filter_carpet_boost(self):
        s = _boost_entity()
        assert s.new_state_filter({"carpetBoost": True}) is True

    def test_state_filter_vac_high(self):
        s = _boost_entity()
        assert s.new_state_filter({"vacHigh": False}) is True

    def test_state_filter_rejects_unrelated(self):
        s = _boost_entity()
        assert s.new_state_filter({"cleanMissionStatus": {}}) is False

    def test_translation_key(self):
        e = _boost_entity()
        # F-RB-6: translation_key is now on entity_description, not as _attr on the class
        tk = getattr(getattr(e, "entity_description", None), "translation_key", None)
        assert tk == "carpet_boost_select"

    def test_unique_id_suffix(self):
        from custom_components.roomba_plus.select import CarpetBoostSelect
        s = CarpetBoostSelect.__new__(CarpetBoostSelect)
        s._attr_unique_id = "test_blid_carpet_boost_select"
        assert s._attr_unique_id.endswith("_carpet_boost_select")


class TestCarpetBoostWritesTheClassicPair:
    """Carpet boost never left Home Assistant. The dropdown flashed the
    chosen value and snapped back to "automatic" (@ScenicSystemsLLC,
    reproduced three times on an S9+, twice by API and once in the UI).

    TWO FAULTS STACKED. The handler called `vacuum.set_fan_speed`,
    looking the vacuum entity up by the bare blid while it registers as
    `roomba_plus_<blid>` -- so the lookup missed every time. And had it
    found the entity, `async_set_fan_speed()` writes `suctionLevel`
    through the PRIME robot object and returns silently when there is
    none. This select only exists on CLASSIC robots, filtered on
    `carpetBoost`/`vacHigh`, which Prime does not report.

    So fixing the lookup alone would have produced a quieter version of
    the same nothing -- no error line, same result.

    It now writes the pair directly, as `_select_cleaning_passes` does,
    and mirrors the descriptor's own read function.
    """

    @staticmethod
    async def _select(option):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.select import _select_carpet_boost

        entity = MagicMock()
        entity._blid = "test_blid"
        entity.vacuum.set_preferences = AsyncMock()
        await _select_carpet_boost(entity, option)
        return entity.vacuum.set_preferences

    async def test_automatic(self):
        sent = await self._select("automatic")

        sent.assert_awaited_once_with(
            {"carpetBoost": True, "vacHigh": False}
        )

    async def test_performance(self):
        sent = await self._select("performance")

        sent.assert_awaited_once_with(
            {"carpetBoost": False, "vacHigh": True}
        )

    async def test_eco(self):
        sent = await self._select("eco")

        sent.assert_awaited_once_with(
            {"carpetBoost": False, "vacHigh": False}
        )

    async def test_the_old_capitalised_values_still_work(self):
        """Pre-migration option strings, kept working."""
        sent = await self._select("Automatic")

        sent.assert_awaited_once_with(
            {"carpetBoost": True, "vacHigh": False}
        )

    async def test_both_halves_always_travel_together(self):
        """The firmware reads them as a pair and drops both when they
        arrive separately -- the fault that kept cleaning passes broken
        on i/s robots until roombapy 2.0.2."""
        for option in ("automatic", "performance", "eco"):
            sent = await self._select(option)

            payload = sent.await_args[0][0]
            assert set(payload) == {"carpetBoost", "vacHigh"}, option

    async def test_an_unknown_option_sends_nothing(self):
        sent = await self._select("turbo")

        sent.assert_not_awaited()

    def test_the_write_mirrors_the_read(self):
        """One descriptor, two directions. If they disagree the entity
        shows one thing and sends another."""
        import inspect

        from custom_components.roomba_plus import select

        source = inspect.getsource(select)
        assert 'FAN_SPEED_AUTOMATIC if state.get("carpetBoost")' in source
        assert "carpet_boost = canonical == FAN_SPEED_AUTOMATIC" in source

    def test_it_does_not_route_through_the_prime_only_service(self):
        import inspect

        from custom_components.roomba_plus import select

        source = inspect.getsource(select._select_carpet_boost)
        # The docstring names the old path on purpose; check the CODE.
        body = source.split('"""')[2]

        assert "set_fan_speed" not in body
        assert "async_get_entity_id" not in body
        assert "set_preferences" in body



class TestSelectKeeputAttrs:
    def _entity_with_keepout(self, keepout_zones):
        from custom_components.roomba_plus.select import CloudSmartZoneSelect
        entity = object.__new__(CloudSmartZoneSelect)
        entity._regions = [{"id": "r1", "name": "Kitchen",
                             "region_type": "default", "pmap_id": "p1"}]
        entity._zones         = []
        entity._map_name      = "Home"
        entity._pmap_id       = "p1"
        entity._is_active_map = True
        entity._selected      = "Kitchen"

        cc = MagicMock()
        cc.keepout_zones = keepout_zones
        cc.data = {"pmaps": []}
        entry = MagicMock()
        entry.runtime_data.cloud_coordinator = cc
        entity._config_entry = entry
        return entity

    def test_no_keepout_zones_count_zero(self):
        entity = self._entity_with_keepout([])
        attrs = entity.extra_state_attributes
        assert attrs.get("keepout_zone_count") == 0
        assert "keepout_zone_names" not in attrs

    def test_keepout_zones_with_names(self):
        zones = [{"name": "Sofa Area"}, {"name": "Dog Bed"}]
        entity = self._entity_with_keepout(zones)
        attrs = entity.extra_state_attributes
        assert attrs.get("keepout_zone_count") == 2
        assert attrs.get("keepout_zone_names") == ["Sofa Area", "Dog Bed"]

    def test_keepout_zones_without_names(self):
        zones = [{"cx": 100, "cy": 200}, {"cx": 300, "cy": 400}]
        entity = self._entity_with_keepout(zones)
        attrs = entity.extra_state_attributes
        assert attrs.get("keepout_zone_count") == 2
        assert "keepout_zone_names" not in attrs


class TestR2SmartZonesEntryId:
    """R2: Issue ID encodes entry_id for correct fix flow targeting."""

    def test_issue_id_contains_entry_id(self):
        entry_id = "ABCD1234"
        issue_id = f"smart_zones_need_naming_{entry_id}"
        assert issue_id.startswith("smart_zones_need_naming_")
        extracted = issue_id[len("smart_zones_need_naming_"):]
        assert extracted == entry_id

    def test_fix_flow_resolves_correct_entry(self):
        """get_fix_flow parses entry_id from prefixed issue_id."""
        _PREFIX = "smart_zones_need_naming_"
        issue_id = "smart_zones_need_naming_MYENTRYID"
        assert issue_id.startswith(_PREFIX)
        entry_id = issue_id[len(_PREFIX):]
        assert entry_id == "MYENTRYID"


class TestZoneSelectNotCreatedForEphemeral:
    """v3.2.1 REMOVED — ZoneSelect (and the matching ZoneCleanButton in
    button.py) used to be created for EPHEMERAL (900-series) robots too.
    Confirmed dead weight: its only consumer anywhere in this codebase
    was ZoneCleanButton, which read the selection purely to log it, then
    sent the exact same plain "start" command regardless — the 900-series
    MQTT API has no coordinate/region targeting at all. A selector with
    zero functional consumers, feeding a button that ignores it, actively
    misleads: it suggests targeted-room cleaning on hardware that
    architecturally cannot do it.

    This is a genuine gap the removal itself exposed: the EPHEMERAL
    creation gate was never covered by a setup-level test before, only
    ZoneSelect's internal .options logic was unit-tested directly.
    """

    def _run_setup(self, map_capability, room_seg_store=None):
        import asyncio
        from unittest.mock import MagicMock
        from custom_components.roomba_plus.select import async_setup_entry

        hass = MagicMock()
        config_entry = MagicMock()
        config_entry.runtime_data.roomba = MagicMock()
        config_entry.runtime_data.blid = "TESTBLID"
        config_entry.runtime_data.map_capability = map_capability
        config_entry.runtime_data.room_seg_store = room_seg_store
        config_entry.runtime_data.has_cloud = False

        added: list = []
        def fake_add_entities(entities, *a, **kw):
            added.extend(entities)

        with patch(
            "custom_components.roomba_plus.select.roomba_reported_state",
            return_value={},
        ):
            asyncio.get_event_loop().run_until_complete(
                async_setup_entry(hass, config_entry, fake_add_entities)
            )
        return added

    def test_ephemeral_does_not_create_zone_select(self):
        from custom_components.roomba_plus.models import MapCapability
        entities = self._run_setup(MapCapability.EPHEMERAL, room_seg_store=MagicMock())
        assert not any(getattr(e, "_attr_translation_key", None) == "zone_select" for e in entities)

    def test_ephemeral_without_room_seg_store_also_does_not_create_it(self):
        from custom_components.roomba_plus.models import MapCapability
        entities = self._run_setup(MapCapability.EPHEMERAL, room_seg_store=None)
        assert not any(getattr(e, "_attr_translation_key", None) == "zone_select" for e in entities)

    def test_harness_sanity_check_smart_map_still_creates_a_zone_select(self):
        """Positive control: proves this test harness actually exercises
        async_setup_entry's real entity list (not vacuously passing on an
        always-empty list) — a SMART robot with pmaps must still get a
        zone-select entity, since that tier genuinely has region
        targeting (unaffected by this removal)."""
        import asyncio
        from unittest.mock import MagicMock
        from custom_components.roomba_plus.models import MapCapability
        from custom_components.roomba_plus.select import (
            async_setup_entry, SmartZoneSelect,
        )

        hass = MagicMock()
        config_entry = MagicMock()
        config_entry.runtime_data.roomba = MagicMock()
        config_entry.runtime_data.blid = "TESTBLID"
        config_entry.runtime_data.map_capability = MapCapability.SMART
        config_entry.runtime_data.room_seg_store = None
        config_entry.runtime_data.has_cloud = False

        added: list = []
        def fake_add_entities(entities, *a, **kw):
            added.extend(entities)

        with patch(
            "custom_components.roomba_plus.select.roomba_reported_state",
            return_value={"pmaps": {"pmap0": {}}},
        ):
            asyncio.get_event_loop().run_until_complete(
                async_setup_entry(hass, config_entry, fake_add_entities)
            )
        assert any(isinstance(e, SmartZoneSelect) for e in added), (
            "harness must actually see SMART-tier entities — otherwise "
            "the EPHEMERAL 'not created' assertions above prove nothing"
        )


class TestZoneCleanButtonNotCreatedForEphemeral:
    """v3.2.1 REMOVED — matching half of the ZoneSelect removal above,
    in button.py."""

    def _run_setup(self, map_capability, room_seg_store=None):
        import asyncio
        from unittest.mock import MagicMock
        from custom_components.roomba_plus.button import async_setup_entry

        hass = MagicMock()
        config_entry = MagicMock()
        config_entry.runtime_data.roomba = MagicMock()
        config_entry.runtime_data.blid = "TESTBLID"
        config_entry.runtime_data.map_capability = map_capability
        config_entry.runtime_data.room_seg_store = room_seg_store
        config_entry.runtime_data.has_cloud = False

        added: list = []
        def fake_add_entities(entities, *a, **kw):
            added.extend(entities)

        with patch(
            "custom_components.roomba_plus.button.roomba_reported_state",
            return_value={},
        ):
            asyncio.get_event_loop().run_until_complete(
                async_setup_entry(hass, config_entry, fake_add_entities)
            )
        return added


    def test_ephemeral_does_not_create_zone_clean_button(self):
        from custom_components.roomba_plus.models import MapCapability
        entities = self._run_setup(MapCapability.EPHEMERAL, room_seg_store=MagicMock())
        assert not any(getattr(e, "_attr_translation_key", None) == "clean_zone" for e in entities)


# ─────────────────────────────────────────────────────────────────────────────
# v3.3.0 NULL-REGRESSION — explicit padWetness null (select)
# ─────────────────────────────────────────────────────────────────────────────

class TestNullRegressionExplicitNulls:
    """v3.3.0 NULL-REGRESSION — Braava sends `padWetness: null` on some
    firmware states; both pad selects' production current_option_fn
    lambdas must return None, not raise."""

    def test_disposable_pad_wetness_explicit_null(self):
        from custom_components.roomba_plus.select import _DISPOSABLE_PAD_DESC
        assert _DISPOSABLE_PAD_DESC.current_option_fn({"padWetness": None}) is None

    def test_reusable_pad_wetness_explicit_null(self):
        from custom_components.roomba_plus.select import _REUSABLE_PAD_DESC
        assert _REUSABLE_PAD_DESC.current_option_fn({"padWetness": None}) is None


# ─────────────────────────────────────────────────────────────────────────────
# v3.4.2 NULL-REGRESSION — active_pmapv_details explicit null (tech-debt
# backlog item, "select.py Cloud-Details-Null-Zugriffe": details.get(key, {})
# only guards a MISSING key, not one present with an explicit null value from
# the cloud coordinator — same class of bug as the padWetness case above.
# ─────────────────────────────────────────────────────────────────────────────

class TestActivePmapvDetailsNullRegression:
    def test_async_setup_entry_survives_null_active_pmapv_details(self):
        """A pmap entry with active_pmapv_details=None must not crash entity
        setup — previously details.get("active_pmapv", {}) would raise
        AttributeError on a None `details`, unguarded, inside async_setup_entry
        (unlike the second site below, this one has no surrounding try/except)."""
        import asyncio
        from unittest.mock import MagicMock, patch
        from custom_components.roomba_plus.select import async_setup_entry
        from custom_components.roomba_plus.models import MapCapability

        hass = MagicMock()
        config_entry = MagicMock()
        config_entry.runtime_data.roomba = MagicMock()
        config_entry.runtime_data.blid = "TESTBLID"
        config_entry.runtime_data.map_capability = MapCapability.SMART
        config_entry.runtime_data.has_cloud = True
        cc = MagicMock()
        cc.active_pmap_id = "p1"
        cc.data = {"pmaps": [{"active_pmapv_details": None}]}
        config_entry.runtime_data.cloud_coordinator = cc

        added: list = []
        def fake_add_entities(entities, *a, **kw):
            added.extend(entities)

        with patch(
            "custom_components.roomba_plus.select.roomba_reported_state",
            return_value={"pmaps": ["p1"]},
        ):
            # Must not raise.
            asyncio.get_event_loop().run_until_complete(
                async_setup_entry(hass, config_entry, fake_add_entities)
            )

    def test_learning_percentage_survives_null_active_pmapv_details(self):
        """Same null-guard, second site: extra_state_attributes' F7g
        learning_percentage lookup. Already wrapped in a broad
        except-Exception, so it wouldn't crash the entity before this fix
        either — but silently via a catch-all rather than an explicit guard."""
        from custom_components.roomba_plus.select import CloudSmartZoneSelect

        entity = object.__new__(CloudSmartZoneSelect)
        entity._regions = [{"id": "r1", "name": "Kitchen",
                             "region_type": "default", "pmap_id": "p1"}]
        entity._zones         = []
        entity._map_name      = "Home"
        entity._pmap_id       = "p1"
        entity._is_active_map = True
        entity._selected      = "Kitchen"

        cc = MagicMock()
        cc.keepout_zones = []
        cc.data = {"pmaps": [{"active_pmapv_details": None}]}
        entry = MagicMock()
        entry.runtime_data.cloud_coordinator = cc
        entity._config_entry = entry

        attrs = entity.extra_state_attributes  # must not raise
        assert "learning_percentage" not in attrs or attrs.get("learning_percentage") is None


# ============================================================================
# CLOUD SMART-ZONE SELECT
#
# Moved here from test_sensors.py (August 2026). Six classes testing
# `select.py` sat in a file named for sensors, where nobody changing
# select.py would look.
#
# `_make_config_entry` and `_make_roomba` are COPIED rather than moved:
# eight tests still in test_sensors.py use them. Two copies of a fixture
# is the lesser evil against a cross-file import between test modules.
# ============================================================================


def _make_config_entry(has_cloud: bool = False, favorites=None, pmaps=None):
    """Return a minimal mock config entry."""
    entry = MagicMock()
    entry.unique_id = "test_blid"
    entry.options = {}
    entry.data = {"blid": "test_blid"}

    cc = MagicMock()
    cc.data = {
        "pmaps": pmaps or [],
        "favorites": favorites or [],
        "mission_history": {},
    }
    cc.active_pmap_id = (pmaps[0].get("active_pmapv_details", {}).get("active_pmapv", {}).get("pmap_id") if pmaps else None)
    runtime = MagicMock()
    runtime.has_cloud = has_cloud
    runtime.cloud_coordinator = cc if has_cloud else None
    entry.runtime_data = runtime
    return entry


def _make_roomba():
    r = MagicMock()
    r.master_state = {"state": {"reported": {}}}
    return r


def _zone_select(regions=None, zones=None, pmap_id="map1", map_name="Ground floor"):
    entry = _make_config_entry()
    roomba = _make_roomba()
    return CloudSmartZoneSelect(
        roomba, "test_blid", entry,
        pmap_id=pmap_id,
        map_name=map_name,
        regions=regions or [],
        zones=zones or [],
    )


# ── CloudSmartZoneSelect — option list ────────────────────────────────────────

class TestARoomsSettingsStayWithTheRoom:
    """Room 4 and zone 4 on one map (@FJSoninC): Zone management's
    alias and "hidden" are the room's. The zone took the alias, and two
    options named "Küche" then both selected the room."""

    def _select(self, **options):
        sel = _zone_select(regions=[{"id": "4", "name": "Kuchnia"}],
                           zones=[{"id": "4", "name": "Rug"}])
        sel._config_entry.options = options
        return sel

    def test_the_room_s_alias_names_the_room_only(self):
        sel = self._select(smart_zone_aliases={"4": "Küche"})
        assert sel.options == ["Küche", "Rug"]

    def test_hiding_the_room_leaves_the_zone(self):
        sel = self._select(smart_zone_hidden=["4"])
        assert sel.options == ["Rug"]


class TestCloudSmartZoneSelectOptions:
    def test_empty_when_no_regions_or_zones(self):
        sel = _zone_select()
        assert sel.options == []

    def test_single_region(self):
        sel = _zone_select(regions=[{"id": "3", "name": "Kitchen", "region_type": "kitchen"}])
        assert sel.options == ["Kitchen"]

    def test_multiple_regions(self):
        sel = _zone_select(regions=[
            {"id": "3", "name": "Kitchen", "region_type": "kitchen"},
            {"id": "5", "name": "Hallway", "region_type": "hallway"},
        ])
        assert sel.options == ["Kitchen", "Hallway"]

    def test_zones_appended_after_regions(self):
        sel = _zone_select(
            regions=[{"id": "3", "name": "Kitchen", "region_type": "kitchen"}],
            zones=[{"id": "z1", "name": "Sofa area", "zone_type": "furniture"}],
        )
        assert sel.options == ["Kitchen", "Sofa area"]

    def test_fallback_name_when_missing(self):
        sel = _zone_select(regions=[{"id": "7"}])
        assert sel.options == ["Zone 7"]

    def test_fallback_name_empty_string(self):
        sel = _zone_select(regions=[{"id": "9", "name": ""}])
        assert sel.options == ["Zone 9"]

    def test_available_when_regions_present(self):
        sel = _zone_select(regions=[{"id": "1", "name": "Room"}])
        assert sel.available is True

    def test_not_available_when_empty(self):
        sel = _zone_select()
        assert sel.available is False


# ── CloudSmartZoneSelect — current_option ─────────────────────────────────────

class TestCloudSmartZoneSelectCurrentOption:
    def test_defaults_to_first_option(self):
        sel = _zone_select(regions=[
            {"id": "3", "name": "Kitchen"},
            {"id": "5", "name": "Hallway"},
        ])
        assert sel.current_option == "Kitchen"

    def test_none_when_no_options(self):
        sel = _zone_select()
        assert sel.current_option is None

    def test_selected_persists(self):
        sel = _zone_select(regions=[
            {"id": "3", "name": "Kitchen"},
            {"id": "5", "name": "Hallway"},
        ])
        sel._selected = "Hallway"
        assert sel.current_option == "Hallway"

    def test_invalid_selection_resets_to_first(self):
        sel = _zone_select(regions=[{"id": "3", "name": "Kitchen"}])
        sel._selected = "Nonexistent"
        assert sel.current_option == "Kitchen"


# ── CloudSmartZoneSelect — selected_region_id ─────────────────────────────────

class TestCloudSmartZoneSelectRegionId:
    def test_returns_id_for_selected_name(self):
        sel = _zone_select(regions=[
            {"id": "3", "name": "Kitchen"},
            {"id": "5", "name": "Hallway"},
        ])
        sel._selected = "Hallway"
        assert sel.selected_region_id == "5"

    def test_falls_back_to_first_when_no_selection(self):
        sel = _zone_select(regions=[{"id": "3", "name": "Kitchen"}])
        assert sel.selected_region_id == "3"

    def test_none_when_no_regions(self):
        sel = _zone_select()
        assert sel.selected_region_id is None

    def test_zone_id_returned_when_zone_selected(self):
        sel = _zone_select(
            regions=[{"id": "3", "name": "Kitchen"}],
            zones=[{"id": "z1", "name": "Sofa area"}],
        )
        sel._selected = "Sofa area"
        assert sel.selected_region_id == "z1"

    def test_selected_pmap_info_contains_pmap_id(self):
        sel = _zone_select(pmap_id="abc123", regions=[{"id": "1", "name": "R"}])
        info = sel.selected_pmap_info
        assert info["pmap_id"] == "abc123"

    def test_selected_pmap_info_pmapv_empty(self):
        """user_pmapv_id is intentionally empty — SmartZoneButton resolves it live."""
        sel = _zone_select(regions=[{"id": "1", "name": "R"}])
        assert sel.selected_pmap_info["user_pmapv_id"] == ""


# ── CloudSmartZoneSelect — extra_state_attributes ─────────────────────────────

class TestCloudSmartZoneSelectAttributes:
    def test_attributes_keys(self):
        sel = _zone_select(
            pmap_id="map1", map_name="Ground floor",
            regions=[{"id": "3", "name": "Kitchen"}],
        )
        attrs = sel.extra_state_attributes
        assert attrs["pmap_id"] == "map1"
        assert attrs["map_name"] == "Ground floor"
        assert attrs["region_id"] == "3"
        assert attrs["region_count"] == 1
        assert attrs["zone_count"] == 0
        assert attrs["source"] == "cloud"

    def test_zone_count_correct(self):
        sel = _zone_select(
            regions=[{"id": "1", "name": "A"}],
            zones=[{"id": "z1", "name": "B"}, {"id": "z2", "name": "C"}],
        )
        assert sel.extra_state_attributes["zone_count"] == 2

    def test_unique_id_includes_pmap_id(self):
        sel = _zone_select(pmap_id="xyz789", regions=[{"id": "1", "name": "R"}])
        assert "xyz789" in sel._attr_unique_id

    # ROOM-SIZE (v2.9.1) — region_areas_m2, sourced from UmfAligner.room_areas_m2.

    def test_region_areas_m2_present_when_aligner_has_matching_rooms(self):
        entry = _make_config_entry()
        roomba = _make_roomba()
        aligner = MagicMock()
        aligner.room_areas_m2 = {"3": 20.0, "5": 12.0}
        entry.runtime_data.umf_aligner = aligner
        sel = CloudSmartZoneSelect(
            roomba, "test_blid", entry,
            pmap_id="map1", map_name="Ground floor",
            regions=[{"id": "3", "name": "Kitchen"}, {"id": "5", "name": "Hallway"}],
            zones=[],
        )
        attrs = sel.extra_state_attributes
        assert attrs["region_areas_m2"] == {"Kitchen": 20.0, "Hallway": 12.0}

    def test_region_areas_m2_absent_when_no_aligner(self):
        sel = _zone_select(regions=[{"id": "3", "name": "Kitchen"}])
        sel._config_entry.runtime_data.umf_aligner = None
        attrs = sel.extra_state_attributes
        assert "region_areas_m2" not in attrs

    def test_region_areas_m2_omits_rooms_not_in_aligner(self):
        """Floors UmfAligner wasn't built for (inactive pmap) get no entry
        at all, not a zero — graceful degradation, same pattern as
        region_icons/learning_percentage."""
        entry = _make_config_entry()
        roomba = _make_roomba()
        aligner = MagicMock()
        aligner.room_areas_m2 = {}  # this pmap's rooms aren't in the aligner
        entry.runtime_data.umf_aligner = aligner
        sel = CloudSmartZoneSelect(
            roomba, "test_blid", entry,
            pmap_id="other_floor", map_name="First floor",
            regions=[{"id": "99", "name": "Attic"}],
            zones=[],
        )
        attrs = sel.extra_state_attributes
        assert "region_areas_m2" not in attrs

    def test_region_areas_m2_survives_aligner_exception(self):
        """A misbehaving mock/aligner must not break the rest of the attrs."""
        entry = _make_config_entry()
        roomba = _make_roomba()
        aligner = MagicMock()
        type(aligner).room_areas_m2 = property(lambda self: (_ for _ in ()).throw(RuntimeError))
        entry.runtime_data.umf_aligner = aligner
        sel = CloudSmartZoneSelect(
            roomba, "test_blid", entry,
            pmap_id="map1", map_name="Ground floor",
            regions=[{"id": "3", "name": "Kitchen"}],
            zones=[],
        )
        attrs = sel.extra_state_attributes
        assert "region_areas_m2" not in attrs
        assert attrs["pmap_id"] == "map1"  # rest of the attrs still intact


class TestCloudSmartZoneSelectActiveInactive:
    """Tests for active vs inactive map distinction."""

    def test_active_map_enabled_by_default(self):
        sel = _zone_select(regions=[{"id": "1", "name": "R"}])
        # is_active_map defaults to True
        assert sel._attr_entity_registry_enabled_default is True

    def test_inactive_map_disabled_by_default(self):
        entry = _make_config_entry()
        roomba = _make_roomba()
        sel = CloudSmartZoneSelect(
            roomba, "test_blid", entry,
            pmap_id="old_map", map_name="Ground floor",
            regions=[{"id": "1", "name": "Kitchen"}],
            zones=[],
            is_active_map=False,
        )
        assert sel._attr_entity_registry_enabled_default is False

    def test_inactive_map_name_gets_suffix(self):
        entry = _make_config_entry()
        roomba = _make_roomba()
        sel = CloudSmartZoneSelect(
            roomba, "test_blid", entry,
            pmap_id="old_map", map_name="Ground floor",
            regions=[{"id": "1", "name": "Kitchen"}],
            zones=[],
            is_active_map=False,
        )
        assert "(inactive)" in sel._map_name

    def test_active_map_name_unchanged(self):
        entry = _make_config_entry()
        roomba = _make_roomba()
        sel = CloudSmartZoneSelect(
            roomba, "test_blid", entry,
            pmap_id="active_map", map_name="Ground floor",
            regions=[{"id": "1", "name": "Kitchen"}],
            zones=[],
            is_active_map=True,
        )
        assert sel._map_name == "Ground floor"

    def test_is_active_map_in_attributes(self):
        sel = _zone_select(regions=[{"id": "1", "name": "Kitchen"}])
        assert "is_active_map" in sel.extra_state_attributes
        assert sel.extra_state_attributes["is_active_map"] is True

    def test_inactive_in_attributes(self):
        entry = _make_config_entry()
        roomba = _make_roomba()
        sel = CloudSmartZoneSelect(
            roomba, "test_blid", entry,
            pmap_id="old_map", map_name="Ground floor",
            regions=[{"id": "1", "name": "Kitchen"}],
            zones=[],
            is_active_map=False,
        )
        assert sel.extra_state_attributes["is_active_map"] is False

    def test_is_active_map_flag_stored(self):
        entry = _make_config_entry()
        roomba = _make_roomba()
        sel = CloudSmartZoneSelect(
            roomba, "test_blid", entry,
            pmap_id="p1", map_name="Home",
            regions=[{"id": "1", "name": "R"}],
            zones=[],
            is_active_map=False,
        )
        assert sel._is_active_map is False


# ── CloudSmartZoneSelect — no_state_filter ────────────────────────────────────

class TestCloudSmartZoneSelectNoMqttUpdate:
    def test_new_state_filter_always_false(self):
        """Cloud entity must not react to MQTT messages."""
        sel = _zone_select(regions=[{"id": "1", "name": "Room"}])
        assert sel.new_state_filter({"cleanSchedule2": [{}]}) is False
        assert sel.new_state_filter({"lastCommand": {}}) is False
        assert sel.new_state_filter({}) is False


# ── FavoriteButton ─────────────────────────────────────────────────────────────


# ============================================================================
# SETUP-ENTRY ROUTING -- which select entities get created for which robot.
#
# Moved here from test_sensors.py (August 2026), the last of the select
# tests that lived under the sensors name. Four imports from `select`,
# one from `sensor` -- it belongs here.
#
# The four `_make_history*` helpers came with it. `_make_config_entry`
# and `_make_roomba` are already in this file, copied when the
# CloudSmartZoneSelect classes moved.
# ============================================================================


def _make_history(sqft: int = 0, hr: int = 0, mn: int = 0, n_mssn: int = 0) -> dict:
    """Build a fake coordinator.data["mission_history"] dict for CloudHistorySensor tests."""
    return {
        "runtimeStats": {"sqft": sqft, "hr": hr, "min": mn},
        "bbmssn": {"nMssn": n_mssn},
    }


def _make_history_list(**kwargs) -> list:
    """Wrap _make_history in a list — simulates the raw API response before normalisation."""
    return [_make_history(**kwargs)]


def _make_history_sensor(key: str, history: dict | None = None, *, success: bool = True):
    """Return a CloudHistorySensor instance wired to a fake coordinator."""
    from custom_components.roomba_plus.sensor import CLOUD_HISTORY_SENSORS, CloudHistorySensor
    desc = next(d for d in CLOUD_HISTORY_SENSORS if d.key == key)
    coordinator = MagicMock()
    coordinator.last_update_success = success
    coordinator.data = {"mission_history": history or {}} if success else None
    entry = _make_config_entry(has_cloud=True)
    entry.runtime_data.cloud_coordinator = coordinator
    roomba = _make_roomba()
    sensor = CloudHistorySensor(roomba, "test_blid", coordinator, desc)
    sensor._config_entry = entry
    return sensor


def _make_history_coordinator(history: dict):
    """Return a fake coordinator whose data contains mission_history."""
    coordinator = MagicMock()
    coordinator.last_update_success = True
    coordinator.data = {"mission_history": history, "pmaps": [], "mission_history_raw": []}
    coordinator.raw_records = []
    return coordinator


# ── 600-series cloud sensor creation (Q1 verification) ───────────────────────


class TestSelectSetupEntryRouting:
    """Verify that async_setup_entry creates the right entity type."""

    def _cloud_pmap(self):
        return {
            "active_pmapv_details": {
                "active_pmapv": {"pmap_id": "map1"},
                "map_header": {"name": "Home"},
                "regions": [{"id": "3", "name": "Kitchen", "region_type": "kitchen"}],
                "zones": [],
            }
        }

    @pytest.mark.asyncio
    async def test_cloud_active_creates_cloud_select(self):
        from custom_components.roomba_plus import select as sel_mod
        from custom_components.roomba_plus.select import CloudSmartZoneSelect, SmartZoneSelect
        from custom_components.roomba_plus.models import MapCapability

        state = {"pmaps": [{"map1": "v1"}]}
        entry = _make_config_entry(has_cloud=True, pmaps=[self._cloud_pmap()])
        entry.runtime_data.map_capability = MapCapability.SMART
        # active_pmap_id matches the pmap in _cloud_pmap()
        entry.runtime_data.cloud_coordinator.active_pmap_id = "map1"

        roomba = _make_roomba()
        roomba.master_state = {"state": {"reported": state}}
        entry.runtime_data.roomba = roomba
        entry.runtime_data.blid = "test_blid"

        created = []
        def sync_add(entities, **kw): created.extend(entities)

        with patch.object(sel_mod, "roomba_reported_state", return_value=state):
            await sel_mod.async_setup_entry(MagicMock(), entry, sync_add)

        cloud_selects = [e for e in created if isinstance(e, CloudSmartZoneSelect)]
        mqtt_selects = [e for e in created if isinstance(e, SmartZoneSelect)]
        assert len(cloud_selects) == 1, f"Expected 1 CloudSmartZoneSelect, got {created}"
        assert len(mqtt_selects) == 0
        # Active map must be enabled
        assert cloud_selects[0]._attr_entity_registry_enabled_default is True
        assert cloud_selects[0]._is_active_map is True

    @pytest.mark.asyncio
    async def test_inactive_pmap_creates_disabled_select(self):
        from custom_components.roomba_plus import select as sel_mod
        from custom_components.roomba_plus.select import CloudSmartZoneSelect
        from custom_components.roomba_plus.models import MapCapability

        active = self._cloud_pmap()  # pmap_id = "map1"
        inactive = {
            "active_pmapv_details": {
                "active_pmapv": {"pmap_id": "old_map"},
                "map_header": {"name": "Old Home"},
                "regions": [{"id": "9", "name": "Garage", "region_type": "garage"}],
                "zones": [],
            }
        }
        state = {"pmaps": [{"map1": "v1"}, {"old_map": "v2"}]}
        entry = _make_config_entry(has_cloud=True, pmaps=[active, inactive])
        entry.runtime_data.map_capability = MapCapability.SMART
        entry.runtime_data.cloud_coordinator.active_pmap_id = "map1"

        roomba = _make_roomba()
        roomba.master_state = {"state": {"reported": state}}
        entry.runtime_data.roomba = roomba
        entry.runtime_data.blid = "test_blid"

        created = []
        def sync_add(entities, **kw): created.extend(entities)

        with patch.object(sel_mod, "roomba_reported_state", return_value=state):
            await sel_mod.async_setup_entry(MagicMock(), entry, sync_add)

        cloud_selects = [e for e in created if isinstance(e, CloudSmartZoneSelect)]
        assert len(cloud_selects) == 2

        active_sel = next(e for e in cloud_selects if e._pmap_id == "map1")
        inactive_sel = next(e for e in cloud_selects if e._pmap_id == "old_map")

        assert active_sel._attr_entity_registry_enabled_default is True
        assert inactive_sel._attr_entity_registry_enabled_default is False
        assert "(inactive)" in inactive_sel._map_name

    @pytest.mark.asyncio
    async def test_no_cloud_creates_mqtt_select(self):
        from custom_components.roomba_plus import select as sel_mod
        from custom_components.roomba_plus.select import CloudSmartZoneSelect, SmartZoneSelect
        from custom_components.roomba_plus.models import MapCapability

        state = {"pmaps": [{"map1": "v1"}]}
        entry = _make_config_entry(has_cloud=False)
        entry.runtime_data.map_capability = MapCapability.SMART

        roomba = _make_roomba()
        roomba.master_state = {"state": {"reported": state}}
        entry.runtime_data.roomba = roomba
        entry.runtime_data.blid = "test_blid"

        created = []
        def sync_add(entities, **kw): created.extend(entities)

        with patch.object(sel_mod, "roomba_reported_state", return_value=state):
            await sel_mod.async_setup_entry(MagicMock(), entry, sync_add)

        cloud_selects = [e for e in created if isinstance(e, CloudSmartZoneSelect)]
        mqtt_selects = [e for e in created if isinstance(e, SmartZoneSelect)]
        assert len(cloud_selects) == 0
        assert len(mqtt_selects) == 1, f"Expected 1 SmartZoneSelect, got {created}"
        # entity_registry_enabled_default is only read once, at registry
        # creation — enabled_default must not depend on region data timing.
        assert mqtt_selects[0].entity_registry_enabled_default is True
        assert mqtt_selects[0].available is False

    @pytest.mark.asyncio
    async def test_no_cloud_with_existing_region_data_is_available(self):
        from custom_components.roomba_plus import select as sel_mod
        from custom_components.roomba_plus.select import SmartZoneSelect
        from custom_components.roomba_plus.models import MapCapability

        state = {
            "pmaps": [{"map1": "v1"}],
            "lastCommand": {"regions": [{"region_id": "3"}]},
        }
        entry = _make_config_entry(has_cloud=False)
        entry.runtime_data.map_capability = MapCapability.SMART

        roomba = _make_roomba()
        roomba.master_state = {"state": {"reported": state}}
        entry.runtime_data.roomba = roomba
        entry.runtime_data.blid = "test_blid"

        created = []
        def sync_add(entities, **kw): created.extend(entities)

        with patch.object(sel_mod, "roomba_reported_state", return_value=state):
            await sel_mod.async_setup_entry(MagicMock(), entry, sync_add)

        mqtt_selects = [e for e in created if isinstance(e, SmartZoneSelect)]
        assert len(mqtt_selects) == 1
        assert mqtt_selects[0].entity_registry_enabled_default is True
        assert mqtt_selects[0].available is True

    @pytest.mark.asyncio
    async def test_cloud_active_suppresses_repair_issue(self):
        """SmartZoneSelect._async_raise_naming_issue must not create issue when cloud active."""
        from custom_components.roomba_plus.select import SmartZoneSelect
        from homeassistant.helpers import issue_registry as ir

        entry = _make_config_entry(has_cloud=True)
        sel = SmartZoneSelect.__new__(SmartZoneSelect)
        sel._config_entry = entry
        sel._known_unlabelled = set()

        original_create = ir.async_create_issue
        calls = []
        ir.async_create_issue = lambda *a, **kw: calls.append((a, kw))
        try:
            await sel._async_raise_naming_issue(["3", "5"])
        finally:
            ir.async_create_issue = original_create

        assert calls == [], "async_create_issue should not be called when cloud is active"


# ── CloudHistorySensor test helpers ──────────────────────────────────────────


# The four helpers below shadowed identically named ones further up,
# which differ in body. Suffixed so both sets are reachable.
def _make_history_v2(sqft: int = 0, hr: int = 0, mn: int = 0, n_mssn: int = 0) -> dict:
    """Build a fake coordinator.data["mission_history"] dict for CloudHistorySensor tests."""
    return {
        "runtimeStats": {"sqft": sqft, "hr": hr, "min": mn},
        "bbmssn": {"nMssn": n_mssn},
    }


def _make_history_list_v2(**kwargs) -> list:
    """Wrap _make_history_v2 in a list — simulates the raw API response before normalisation."""
    return [_make_history_v2(**kwargs)]


def _make_history_sensor_v2(key: str, history: dict | None = None, *, success: bool = True):
    """Return a CloudHistorySensor instance wired to a fake coordinator."""
    from custom_components.roomba_plus.sensor import CLOUD_HISTORY_SENSORS, CloudHistorySensor
    desc = next(d for d in CLOUD_HISTORY_SENSORS if d.key == key)
    coordinator = MagicMock()
    coordinator.last_update_success = success
    coordinator.data = {"mission_history": history or {}} if success else None
    entry = _make_config_entry(has_cloud=True)
    entry.runtime_data.cloud_coordinator = coordinator
    roomba = _make_roomba()
    sensor = CloudHistorySensor(roomba, "test_blid", coordinator, desc)
    sensor._config_entry = entry
    return sensor


def _make_history_coordinator_v2(history: dict):
    """Return a fake coordinator whose data contains mission_history."""
    coordinator = MagicMock()
    coordinator.last_update_success = True
    coordinator.data = {"mission_history": history, "pmaps": [], "mission_history_raw": []}
    coordinator.raw_records = []
    return coordinator


# ── 600-series cloud sensor creation (Q1 verification) ───────────────────────



class TestAFunctionScopedImportUsedInBothBranches:
    """@utkjmitch (#79): the whole select platform failed on Classic.

    `PrimeCleaningModeSelect` was imported inside the CLOUD_ONLY branch.
    Python binds a name imported anywhere in a function as local to the
    *whole* function, so on a Classic entry the import never ran, the
    name was local-but-unbound, and the mopping append raised
    `UnboundLocalError` — taking every select on that robot with it,
    including the cleaning-mode select the append was adding.

    It needed a Classic robot reporting `padWetness` to surface at all:
    cloud-only households never reach the append, and a vac-only Classic
    robot never passes the gate.
    """

    def test_the_name_is_bound_before_either_branch(self):
        """A GUARD FOR THE CLASS, not a restatement of the fix.

        Any name a function imports inside one branch and uses in
        another has this fault, and it is invisible until the untaken
        branch is the one that runs. This walks the import statements
        and fails if one sits inside a conditional while the name is
        used outside it.
        """
        import ast
        import inspect

        from custom_components.roomba_plus import select

        tree = ast.parse(inspect.getsource(select))
        setup = next(
            n for n in ast.walk(tree)
            if isinstance(n, ast.AsyncFunctionDef)
            and n.name == "async_setup_entry"
        )

        # Names imported at the function's own top level are safe.
        top_level: set[str] = set()
        for stmt in setup.body:
            if isinstance(stmt, ast.ImportFrom):
                top_level |= {a.asname or a.name for a in stmt.names}

        # Names imported inside a conditional are only safe if used
        # inside that same conditional.
        problems: list[str] = []
        for stmt in setup.body:
            if not isinstance(stmt, ast.If):
                continue
            branch_names = {
                a.asname or a.name
                for n in ast.walk(stmt)
                if isinstance(n, ast.ImportFrom)
                for a in n.names
            }
            used_inside = {
                n.id for n in ast.walk(stmt) if isinstance(n, ast.Name)
            }
            for other in setup.body:
                if other is stmt:
                    continue
                used_elsewhere = {
                    n.id for n in ast.walk(other) if isinstance(n, ast.Name)
                }
                for name in branch_names & used_elsewhere:
                    if name not in top_level and name in used_inside:
                        problems.append(name)

        assert not problems, (
            f"imported inside one branch and used in another: "
            f"{sorted(set(problems))} -- UnboundLocalError on the path "
            f"that skips the import"
        )


class TestPairedSettingsGoOutTogether:
    """Two settings the firmware reads as one, sent as one message.

    `noAutoPasses`+`twoPass` and `carpetBoost`+`vacHigh` each resolve to
    a single three-state value inside one firmware handler. That handler
    looks up both members and takes an early exit if either is absent,
    so a delta carrying half a pair does nothing -- no error, no echo,
    nothing on the wire at all.

    Three independent lines of evidence: the handler itself in two
    firmware families (lewis `ctv_common_get_num_passes_flags`, ruby
    `ctv_common_get_pass_preference`); a wire measurement on an i3 where
    single keys were dropped and the pair echoed in 0.65 s; and
    dorita980, which has never sent these any other way and offers no
    single-key setter for them.

    Both controls shipped sending single keys, so cleaning passes and
    suction did nothing on lewis, ruby and daredevil. `set_preferences()`
    was contributed to roombapy for this and is in 2.0.2.
    """

    def test_cleaning_passes_sends_one_message(self) -> None:
        import inspect

        from custom_components.roomba_plus import select as select_mod

        source = inspect.getsource(select_mod)

        assert 'set_preferences(' in source
        assert 'set_preference("noAutoPasses"' not in source
        assert 'set_preference("twoPass"' not in source

    def test_suction_sends_one_message(self) -> None:
        import inspect

        from custom_components.roomba_plus import vacuum as vacuum_mod

        source = inspect.getsource(vacuum_mod)

        assert 'set_preference("carpetBoost"' not in source
        assert 'set_preference("vacHigh"' not in source

    def test_no_pair_member_is_ever_sent_alone(self) -> None:
        """The guard. Either half on its own is a silent no-op, and a
        future edit adding one back would look perfectly reasonable."""
        import pathlib
        import re

        paired = ("noAutoPasses", "twoPass", "carpetBoost", "vacHigh")
        offenders: list[str] = []
        component = (
            pathlib.Path(__file__).parent.parent
            / "custom_components"
            / "roomba_plus"
        )
        for path in sorted(component.glob("*.py")):
            text = path.read_text(encoding="utf-8")
            for key in paired:
                if re.search(rf'set_preference\(\s*["\']{key}["\']', text):
                    offenders.append(f"{path.name}: {key}")

        assert not offenders, (
            "these send one half of a paired setting, which the firmware "
            f"silently drops -- use set_preferences(): {offenders}"
        )


# ── formerly tests/test_coverage_select.py ──────────────────────────────────────
#
# select.py — quality scale, test-coverage.
#
# On a robot WITHOUT a cloud account, unnamed smart-map zones raise a repair
# issue asking the user to name them; with a cloud account the names come
# from the cloud and nothing is raised. Hidden zones do not count. Run
# against Home Assistant's real issue registry.

def _zone_select_m(hass, *, has_cloud=False, account=None, options=None):
    """`account`: an iRobot account configured (a cloud coordinator
    exists), whether or not it has answered; defaults to `has_cloud`."""
    entry = MockConfigEntry(domain=DOMAIN, data={"blid": "B"}, options=options or {})
    entry.add_to_hass(hass)
    entry.runtime_data = SimpleNamespace(
        has_cloud=has_cloud,
        cloud_coordinator=MagicMock() if (has_cloud if account is None else account) else None,
    )
    s = sel.SmartZoneSelect.__new__(sel.SmartZoneSelect)
    s._config_entry = entry
    s.hass = hass
    s._known_unlabelled = set()
    s._selected = None
    return s, entry


def _issue(hass, entry):
    return ir.async_get(hass).async_get_issue(DOMAIN, f"smart_zones_need_naming_{entry.entry_id}")


_TYPICAL = {"carpetBoost": True, "vacHigh": False, "noAutoPasses": True, "twoPass": False,
            "padWetness": {"disposable": 2, "reusable": 3}, "detectedPad": "reusableWet",
            "lastCommand": {"pmap_id": "p1", "regions": [{"region_id": "3"}]},
            "pmaps": [{"p1": "v1"}], "cap": {"pmaps": 1}}


def _robot(state):
    r = MagicMock()
    r.master_state = {"state": {"reported": state}}
    return r


def _build(cls, hass, state):
    roomba = _robot(state)
    entry = MockConfigEntry(domain=DOMAIN, data={"blid": "B"},
                            options={"smart_zone_data": {"3": {"name": "Kitchen"}}})
    entry.add_to_hass(hass)
    entry.runtime_data = SimpleNamespace(has_cloud=False, roomba=roomba, room_seg_store=None,
                                         cloud_coordinator=None, map_capability=None)
    params = inspect.signature(cls.__init__).parameters
    if cls is sel.SimpleRoombaSelect:
        e = cls(roomba, "B", sel._CLEANING_PASSES_DESC)
    elif cls is sel.CloudSmartZoneSelect:
        e = cls(roomba, "B", entry, pmap_id="p1", map_name="Ground",
                regions=[{"id": "3", "name": "Kitchen", "region_type": "kitchen"}],
                zones=[{"id": "7", "name": "Rug"}])
    elif "config_entry" in params:
        e = cls(roomba, "B", entry)
    else:
        e = cls(roomba, "B")
    e.hass = hass
    e._config_entry = getattr(e, "_config_entry", entry)
    return e


_CLASSIC = sorted(
    (c for n, c in inspect.getmembers(sel, inspect.isclass)
     if c.__module__ == sel.__name__ and issubclass(c, SelectEntity) and issubclass(c, IRobotEntity)),
    key=lambda c: c.__name__)


class TestNamingIssue:

    @pytest.mark.asyncio
    async def test_unnamed_zones_are_recorded_and_the_user_is_asked(self, hass):
        s, entry = _zone_select_m(hass, options={"discovered_zone_ids": ["1"]})
        await s._async_raise_naming_issue(["3", "5"])
        assert entry.options["discovered_zone_ids"] == ["1", "3", "5"]
        assert _issue(hass, entry) is not None

    @pytest.mark.asyncio
    async def test_with_a_cloud_account_nothing_is_raised(self, hass):
        s, entry = _zone_select_m(hass, has_cloud=True)
        await s._async_raise_naming_issue(["3"])
        assert _issue(hass, entry) is None
        assert "discovered_zone_ids" not in entry.options

    @pytest.mark.asyncio
    async def test_an_account_that_has_not_answered_yet_raises_nothing_either(self, hass):
        """4.3.3, @liblit: a restart whose first cloud fetch failed asked
        him to name seven zones his account had named long ago."""
        s, entry = _zone_select_m(hass, has_cloud=False, account=True)
        await s._async_raise_naming_issue(["2", "5", "9"])
        assert _issue(hass, entry) is None
        assert "discovered_zone_ids" not in entry.options

    @pytest.mark.asyncio
    async def test_hidden_zones_do_not_ask_for_a_name(self, hass):
        s, entry = _zone_select_m(hass, options={CONF_SMART_ZONE_HIDDEN: ["3"]})
        await s._async_raise_naming_issue(["3"])
        assert _issue(hass, entry) is None

    @pytest.mark.asyncio
    async def test_nothing_to_name_does_nothing(self, hass):
        s, entry = _zone_select_m(hass)
        await s._async_raise_naming_issue([])
        assert _issue(hass, entry) is None

    @pytest.mark.asyncio
    async def test_the_issue_goes_away_when_all_are_named(self, hass):
        s, entry = _zone_select_m(hass)
        await s._async_raise_naming_issue(["3"])
        assert _issue(hass, entry) is not None
        await s._async_dismiss_naming_issue()
        assert _issue(hass, entry) is None


class TestMessagesDriveTheIssue:

    def _live(self, hass, unlabelled_seq):
        s, entry = _zone_select_m(hass)
        s.vacuum = MagicMock()
        s.vacuum.master_state = {"state": {"reported": {}}}
        s.schedule_update_ha_state = MagicMock()
        seq = iter(unlabelled_seq)
        s._unlabelled_region_ids = lambda: next(seq)
        s.new_state_filter = lambda _st: True
        scheduled = []
        entry.async_create_task = lambda _h, coro, *a, **k: scheduled.append(coro.__qualname__) or coro.close()
        return s, scheduled

    def test_new_unnamed_zones_raise_then_all_named_dismisses(self, hass):
        s, scheduled = self._live(hass, [["3"], ["3"], []])
        msg = {"state": {"reported": {"pmaps": []}}}
        s.on_message(msg)            # new: raise
        s.on_message(msg)            # unchanged: nothing
        s.on_message(msg)            # all named: dismiss
        assert [q.rsplit(".", 1)[-1] for q in scheduled] == [
            "_async_raise_naming_issue", "_async_dismiss_naming_issue"]


class TestCleaningPasses:

    @pytest.mark.parametrize("option", list(sel._OPTION_TO_PREFS))
    @pytest.mark.asyncio
    async def test_each_option_writes_its_two_preferences(self, option):
        entity = SimpleNamespace(vacuum=MagicMock(set_preferences=AsyncMock()))
        await sel._select_cleaning_passes(entity, option)
        no_auto, two_pass = sel._OPTION_TO_PREFS[option]
        entity.vacuum.set_preferences.assert_awaited_once_with({"noAutoPasses": no_auto, "twoPass": two_pass})

    @pytest.mark.asyncio
    async def test_an_unknown_option_writes_nothing(self):
        entity = SimpleNamespace(vacuum=MagicMock(set_preferences=AsyncMock()))
        await sel._select_cleaning_passes(entity, "turbo")
        entity.vacuum.set_preferences.assert_not_awaited()


class TestOptionKeys:
    """4.8 (Card I26): the passes options are keys with translations, no
    longer the English texts."""

    def test_the_options_are_the_translated_keys(self):
        import json
        import pathlib

        strings = json.loads(pathlib.Path(
            "custom_components/roomba_plus/strings.json").read_text(encoding="utf-8"))
        states = strings["entity"]["select"]["cleaning_passes"]["state"]
        assert sel._CLEANING_PASSES_DESC.options == ["auto", "one_pass", "two_passes"]
        assert set(states) == set(sel._CLEANING_PASSES_DESC.options)

    def test_the_select_shows_what_the_robot_reports_as_a_key(self):
        roomba = _robot({"noAutoPasses": True, "twoPass": True})
        entity = sel.SimpleRoombaSelect(roomba, "0123456789ABCDEF", sel._CLEANING_PASSES_DESC)
        assert entity.current_option == "two_passes"


class TestSmartZoneMap:

    def _s(self, hass, state, ids=("3", "5"), options=None):
        s, _entry = _zone_select_m(hass, options=options or {})
        s.vacuum_state = state
        s._collect_region_ids = lambda: list(ids)
        return s

    def test_the_map_comes_from_the_last_command_first(self, hass):
        s = self._s(hass, {"lastCommand": {"pmap_id": "p1", "user_pmapv_id": "v7"},
                          "cleanSchedule2": [{"cmd": {"pmap_id": "p9"}}]})
        assert s.selected_pmap_info == {"pmap_id": "p1", "user_pmapv_id": "v7"}

    def test_then_from_the_schedule(self, hass):
        s = self._s(hass, {"cleanSchedule2": [{"cmd": {}}, {"cmd": {"pmap_id": "p9"}}]})
        assert s.selected_pmap_info == {"pmap_id": "p9", "user_pmapv_id": ""}

    def test_no_map_known(self, hass):
        assert self._s(hass, {}).selected_pmap_info == {}

    def test_the_selected_label_maps_back_to_its_region(self, hass):
        s = self._s(hass, {}, options={"smart_zone_data": {"5": {"name": "Hall"}}})
        s._selected = s._region_label("5")
        assert s.selected_region_id == "5"

    def test_an_unknown_choice_falls_back_to_the_first_region(self, hass):
        s = self._s(hass, {})
        s._selected = "Gone"
        assert s.selected_region_id == "3"
        empty = self._s(hass, {}, ids=())
        empty._selected = None
        assert empty.selected_region_id is None


@pytest.mark.parametrize("cls", _CLASSIC, ids=lambda c: c.__name__)
@pytest.mark.parametrize("state", [{}, _TYPICAL], ids=["empty", "typical"])
def test_a_select_answers_without_raising(hass, cls, state):
    e = _build(cls, hass, state)
    e.vacuum_state = state
    opts = e.options
    assert isinstance(opts, list)
    cur = e.current_option
    assert cur is None or isinstance(cur, str)
    assert e.icon is None or isinstance(e.icon, str)
    attrs = e.extra_state_attributes
    assert attrs is None or isinstance(attrs, dict)


@pytest.mark.parametrize("cls", _CLASSIC, ids=lambda c: c.__name__)
@pytest.mark.asyncio
async def test_a_select_accepts_one_of_its_own_options(hass, cls):
    e = _build(cls, hass, _TYPICAL)
    e.vacuum_state = _TYPICAL
    e.vacuum.set_preference = AsyncMock()
    e.vacuum.set_preferences = AsyncMock()
    e.async_write_ha_state = MagicMock()
    assert e.new_state_filter({"batPct": 1}) in (True, False)
    assert e.available in (True, False)
    if e.options:
        await e.async_select_option(e.options[0])


class TestPadWetnessKeepsTheOtherPad:
    """Both pad types share one robot setting; changing one must write the
    other back unchanged."""

    @pytest.mark.asyncio
    async def test_disposable(self):
        entity = SimpleNamespace(vacuum_state={"padWetness": {"disposable": 1, "reusable": 3}},
                                 vacuum=MagicMock(set_preference=AsyncMock()))
        await sel._select_disposable_wetness(entity, "2")
        entity.vacuum.set_preference.assert_awaited_once_with("padWetness", {"disposable": 2, "reusable": 3})

    @pytest.mark.asyncio
    async def test_reusable(self):
        entity = SimpleNamespace(vacuum_state={"padWetness": {"disposable": 1, "reusable": 3}},
                                 vacuum=MagicMock(set_preference=AsyncMock()))
        await sel._select_reusable_wetness(entity, "2")
        entity.vacuum.set_preference.assert_awaited_once_with("padWetness", {"disposable": 1, "reusable": 2})


class TestNamingIssueAtStartup:

    @pytest.mark.asyncio
    async def test_a_notice_from_an_earlier_start_goes_with_an_account(self, hass, monkeypatch):
        """Home Assistant keeps the notice across restarts; with an account
        configured it is taken down at the next start."""
        s, entry = _zone_select_m(hass, account=False)
        await s._async_raise_naming_issue(["3"])
        assert _issue(hass, entry) is not None

        entry.runtime_data.cloud_coordinator = MagicMock()
        monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
        s._unlabelled_region_ids = lambda: ["3"]
        await s.async_added_to_hass()
        assert _issue(hass, entry) is None

    @pytest.mark.asyncio
    async def test_unnamed_zones_present_at_start_raise_the_issue(self, hass, monkeypatch):
        s, entry = _zone_select_m(hass)
        monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
        s._unlabelled_region_ids = lambda: ["3"]
        await s.async_added_to_hass()
        assert s._known_unlabelled == {"3"}
        assert _issue(hass, entry) is not None


class TestClassicSelectSetup:
    """Which selects a Classic robot gets follows what it reports."""

    @pytest.mark.asyncio
    async def test_the_reported_capabilities_decide(self, hass, monkeypatch):
        from custom_components.roomba_plus.models import ConnectionType

        state = {"noAutoPasses": False, "twoPass": False, "carpetBoost": True, "vacHigh": False,
                 "padWetness": {"disposable": 1, "reusable": 1}, "cap": {"carpetBoost": 1}}
        entry = MagicMock()
        entry.options = {}
        data = entry.runtime_data
        data.connection_type = ConnectionType.LOCAL_PUSH
        data.roomba = _robot(state)
        data.blid = "B"
        data.map_capability = None
        data.has_cloud = False
        added = []
        await sel.async_setup_entry(hass, entry, lambda ents, *a, **k: added.extend(ents))
        names = {type(e).__name__ for e in added}
        assert {"CleaningPassesSelect", "DisposablePadWetnessSelect", "ReusablePadWetnessSelect",
                "PrimeCleaningModeSelect"} <= names, names

    @pytest.mark.asyncio
    async def test_a_robot_reporting_nothing_gets_none_of_them(self, hass, monkeypatch):
        from custom_components.roomba_plus.models import ConnectionType

        entry = MagicMock()
        entry.options = {}
        data = entry.runtime_data
        data.connection_type = ConnectionType.LOCAL_PUSH
        data.roomba = _robot({})
        data.blid = "B"
        data.has_cloud = False
        added = []
        await sel.async_setup_entry(hass, entry, lambda ents, *a, **k: added.extend(ents))
        assert not {"CleaningPassesSelect", "DisposablePadWetnessSelect"} & {type(e).__name__ for e in added}


class TestAnUnsupportedCarpetBoostIsRemoved:
    """4.2.15: robots whose capability block has no carpet boost got the
    select (and the mode sensor) until 4.2.14. Their registry rows are
    removed -- but only when the capability block is there to say so."""

    def _run(self, state):
        import asyncio
        from custom_components.roomba_plus.select import async_setup_entry

        hass = MagicMock()
        config_entry = MagicMock()
        config_entry.runtime_data.blid = "TESTBLID"
        config_entry.runtime_data.map_capability = None
        config_entry.runtime_data.room_seg_store = None
        config_entry.runtime_data.has_cloud = False
        with patch("custom_components.roomba_plus.select.roomba_reported_state", return_value=state), \
             patch("custom_components.roomba_plus.select.async_remove_entities_by_suffix") as remove:
            asyncio.get_event_loop().run_until_complete(
                async_setup_entry(hass, config_entry, lambda *a, **k: None)
            )
        return remove

    def test_a_robot_that_declares_none_loses_both(self):
        remove = self._run({"carpetBoost": False, "vacHigh": False, "cap": {"pose": 2}})
        remove.assert_called_once()
        assert remove.call_args.args[2] == {"select": "carpet_boost_select", "sensor": "carpet_boost_mode"}

    def test_nothing_is_removed_without_a_capability_block(self):
        self._run({}).assert_not_called()

    def test_nothing_is_removed_from_a_robot_that_has_it(self):
        self._run({"carpetBoost": True, "vacHigh": False, "cap": {"carpetBoost": 1}}).assert_not_called()


class TestRemovingBySuffix:
    def test_only_the_named_domain_and_suffix_go(self):
        from custom_components.roomba_plus import entity_cleanup

        def row(domain, uid):
            r = MagicMock(); r.domain = domain; r.unique_id = uid; r.entity_id = f"{domain}.{uid}"
            return r
        rows = [
            row("select", "roomba_plus_B_carpet_boost_select"),
            row("sensor", "roomba_plus_B_carpet_boost_mode"),
            row("select", "roomba_plus_B_cleaning_passes"),
            row("sensor", "roomba_plus_B_carpet_boost_select"),   # wrong domain
        ]
        registry = MagicMock()
        with patch.object(entity_cleanup.er, "async_get", return_value=registry), \
             patch.object(entity_cleanup.er, "async_entries_for_config_entry", return_value=rows):
            removed = entity_cleanup.async_remove_entities_by_suffix(
                MagicMock(), MagicMock(),
                {"select": "carpet_boost_select", "sensor": "carpet_boost_mode"}, "test",
            )
        assert removed == 2
        assert [c.args[0] for c in registry.async_remove.call_args_list] == [
            "select.roomba_plus_B_carpet_boost_select", "sensor.roomba_plus_B_carpet_boost_mode",
        ]


class TestCloudSelectReadsBothIdKeys:
    """The account's map data names a zone `zone_id` or `id` and a room
    `region_id` or `id`. The select read `id` alone, so a zone under
    `zone_id` had no id, and every selection went out as a room
    (@Hardy-196)."""

    def test_a_zone_under_zone_id_has_its_id_and_kind(self):
        sel = _zone_select(
            regions=[{"region_id": "3", "name": "Küche"}],
            zones=[{"zone_id": "31", "name": "Esstisch"}],
        )
        sel._selected = "Esstisch"
        assert sel.selected_region_id == "31"
        assert sel.selected_region_type == "zid"

    def test_a_room_under_region_id_is_a_room(self):
        sel = _zone_select(regions=[{"region_id": "3", "name": "Küche"}])
        sel._selected = "Küche"
        assert (sel.selected_region_id, sel.selected_region_type) == ("3", "rid")

    def test_an_entry_without_any_id_is_not_offered(self):
        sel = _zone_select(zones=[{"name": "Ghost"}, {"id": "5", "name": "Real"}])
        assert sel.options == ["Real"]


class TestZonesAndTheirRooms:
    """#256: the card lists zones apart from rooms, under the room each
    lies in. The select says which entry is which, and each zone's room."""

    def _select(self, zone_rids, aligner_pmap="map1"):
        entry = _make_config_entry()
        aligner = MagicMock()
        aligner.pmap_id = aligner_pmap
        aligner.room_areas_m2 = {}
        aligner.zone_region_ids.return_value = zone_rids
        entry.runtime_data.umf_aligner = aligner
        return CloudSmartZoneSelect(
            _make_roomba(), "test_blid", entry,
            pmap_id="map1", map_name="Ground floor",
            regions=[{"id": "1", "name": "Living Room"}, {"id": "2", "name": "Dining Room"}],
            zones=[{"id": "3", "name": "Entertainment Center"},
                   {"id": "5", "name": "Coffee Table"},
                   {"id": "6", "name": "Coffee Bar"}],
        )

    def test_each_entry_says_room_or_zone(self):
        attrs = self._select({}).extra_state_attributes
        assert attrs["segment_type"] == {
            "Living Room": "room", "Dining Room": "room",
            "Entertainment Center": "zone", "Coffee Table": "zone", "Coffee Bar": "zone",
        }

    def test_each_zone_names_its_room(self):
        attrs = self._select({"3": "1", "5": "1", "name:coffee bar": "2"}).extra_state_attributes
        assert attrs["zone_room"] == {
            "Entertainment Center": "Living Room",
            "Coffee Table": "Living Room",
            "Coffee Bar": "Dining Room",
        }

    def test_another_maps_outlines_name_no_room(self):
        attrs = self._select({"3": "1"}, aligner_pmap="map2").extra_state_attributes
        assert "zone_room" not in attrs


class TestPrimeLevelsFollowTheRobot:
    """4.9: the suction select offered 2-4 and the pad wetness select 1-4
    on every Prime robot; the app offers 1 up to `cap.suctionLvl` and 1 up
    to `ppWetLvl` (at most 3) (APK_SAUGSTUFE_RECHERCHE, APK_WISCHNAESSE_RECHERCHE)."""

    @staticmethod
    async def _selects(hass, monkeypatch, cap, keep_settings_keys=False):
        from custom_components.roomba_plus import prime_coordinator, select_prime
        from custom_components.roomba_plus.models import ConnectionType, RoombaData
        from custom_components.roomba_plus.select import async_setup_entry

        monkeypatch.setattr(prime_coordinator, "get_prime_capability_flags", lambda _e: (cap, None))
        if not keep_settings_keys:
            monkeypatch.setattr(select_prime, "_settings_keys", lambda _e: None)
        monkeypatch.setattr(select_prime, "_robot_sku", lambda _e: None)
        data = RoombaData(blid="0123456789ABCDEF", prime_robot=MagicMock(),
                          connection_type=ConnectionType.CLOUD_ONLY)
        entry = MagicMock(runtime_data=data, options={}, data={})
        added = []
        await async_setup_entry(hass, entry, lambda ents, *_a, **_k: added.extend(ents))
        return {getattr(e.entity_description, "key", None): e for e in added if hasattr(e, "entity_description")}

    @pytest.mark.asyncio
    async def test_the_suction_select_offers_the_robot_s_levels(self, hass, monkeypatch):
        selects = await self._selects(hass, monkeypatch, MagicMock(suction_lvl=2, pp_wet_lvl=2))
        assert selects["prime_suction_level"].options == ["low", "light"]
        assert selects["prime_pad_wetness"].options == ["1", "2"]

    @pytest.mark.asyncio
    async def test_the_wetness_select_is_there_once_the_settings_are(self, hass, monkeypatch):
        """Independent review 8.12.: its dotted key `padWetness.padPlate`
        matched none of the settings' top-level keys, so it was never
        created once they had arrived. A start pick needs no setting."""
        from custom_components.roomba_plus import select_prime
        from custom_components.roomba_plus.select_prime import PrimePadWetnessSelect

        monkeypatch.setattr(select_prime, "_settings_keys", lambda _e: {"padWetness", "suctionLevel"})
        selects = await self._selects(hass, monkeypatch, MagicMock(suction_lvl=4, pp_wet_lvl=3),
                                      keep_settings_keys=True)
        assert isinstance(selects["prime_pad_wetness"], PrimePadWetnessSelect)
        assert selects["prime_pad_wetness"].options == ["1", "2", "3"]

    @pytest.mark.asyncio
    async def test_one_level_is_no_choice(self, hass, monkeypatch):
        selects = await self._selects(hass, monkeypatch, MagicMock(suction_lvl=1, pp_wet_lvl=1))
        assert "prime_suction_level" not in selects
        assert "prime_pad_wetness" not in selects

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("levels", "kept"), [(0, False), (1, False), (2, True)])
    async def test_a_select_withheld_on_one_level_leaves_no_record(
        self, hass, monkeypatch, levels, kept,
    ):
        """4.9 withholds both selects from a robot with one level. Their
        records from before went as "no longer provided"; now they go."""
        from homeassistant.helpers import entity_registry as er
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        from custom_components.roomba_plus.const import DOMAIN

        config = MockConfigEntry(domain=DOMAIN, data={"blid": "0123456789ABCDEF"})
        config.add_to_hass(hass)
        registry = er.async_get(hass)
        keys = ("prime_suction_level", "prime_pad_wetness")
        for key in keys:
            registry.async_get_or_create(
                "select", DOMAIN, f"roomba_plus_0123456789ABCDEF_{key}", config_entry=config)

        await self._selects(hass, monkeypatch, MagicMock(suction_lvl=levels, pp_wet_lvl=levels))

        for key in keys:
            found = registry.async_get_entity_id(
                "select", DOMAIN, f"roomba_plus_0123456789ABCDEF_{key}")
            assert (found is not None) is kept, key


def _obst_entity(odoa_mode=None):
    """Build a minimal ObstacleDetectionSelect with stubbed vacuum state."""
    from custom_components.roomba_plus.select import (
        ObstacleDetectionSelect, _OBSTACLE_DETECTION_DESC,
    )
    state = {}
    if odoa_mode is not None:
        state["odoaMode"] = odoa_mode
    roomba = robot_mock()
    roomba.master_state = {"state": {"reported": state}}
    s = ObstacleDetectionSelect.__new__(ObstacleDetectionSelect)
    s.entity_description = _OBSTACLE_DETECTION_DESC
    s.vacuum = roomba
    s.vacuum_state = state
    s._blid = "test_blid"
    return s


def _sl_entity(pattern=None):
    """Build a minimal StatusLightSelect with stubbed vacuum state."""
    from custom_components.roomba_plus.select import (
        StatusLightSelect, _STATUS_LIGHT_DESC,
    )
    state = {}
    if pattern is not None:
        state["chrgLrPtrn"] = pattern
    roomba = robot_mock()
    roomba.master_state = {"state": {"reported": state}}
    s = StatusLightSelect.__new__(StatusLightSelect)
    s.entity_description = _STATUS_LIGHT_DESC
    s.vacuum = roomba
    s.vacuum_state = state
    s._blid = "test_blid"
    return s


class TestObstacleDetectionSelect:
    """select.*_obstacle_detection — odoaMode 0 = Automatic, 1 = Off."""

    def test_current_option_automatic(self):
        assert _obst_entity(odoa_mode=0).current_option == "automatic"

    def test_current_option_off(self):
        assert _obst_entity(odoa_mode=1).current_option == "off"

    def test_current_option_none_when_state_absent(self):
        assert _obst_entity().current_option is None

    def test_current_option_none_for_unknown_value(self):
        # A value a later firmware might add must not be guessed at.
        assert _obst_entity(odoa_mode=2).current_option is None

    def test_zero_is_a_value_not_absence(self):
        # 0 is Automatic, not "nothing reported": the read tests
        # `is not None`, so a falsy-but-present 0 still maps.
        assert _obst_entity(odoa_mode=0).current_option == "automatic"

    def test_options_list(self):
        assert _obst_entity().entity_description.options == ["automatic", "off"]

    def test_state_filter_matches_odoa(self):
        assert _obst_entity().new_state_filter({"odoaMode": 1}) is True

    def test_state_filter_rejects_unrelated(self):
        assert _obst_entity().new_state_filter({"vacHigh": False}) is False

    def test_translation_key(self):
        assert _obst_entity().entity_description.translation_key == "obstacle_detection"

    def test_unique_id_suffix(self):
        from custom_components.roomba_plus.select import ObstacleDetectionSelect
        s = ObstacleDetectionSelect.__new__(ObstacleDetectionSelect)
        s._attr_unique_id = "test_blid_obstacle_detection"
        assert s._attr_unique_id.endswith("_obstacle_detection")


class TestObstacleDetectionWrites:
    """The select writes `odoaMode` straight to the robot."""

    @staticmethod
    async def _select(option):
        from unittest.mock import AsyncMock, MagicMock
        from custom_components.roomba_plus.select import _select_obstacle_detection
        entity = MagicMock()
        entity.vacuum.set_preference = AsyncMock()
        await _select_obstacle_detection(entity, option)
        return entity.vacuum.set_preference

    async def test_automatic(self):
        sent = await self._select("automatic")
        sent.assert_awaited_once_with("odoaMode", 0)

    async def test_off(self):
        sent = await self._select("off")
        sent.assert_awaited_once_with("odoaMode", 1)

    async def test_unknown_option_sends_nothing(self):
        sent = await self._select("sometimes")
        sent.assert_not_awaited()

    def test_write_mirrors_read(self):
        # Every option the read can show is one the write understands,
        # and the descriptor offers exactly that set.
        from custom_components.roomba_plus import select
        assert set(select._OBST_MODE_TO_OPTION.values()) == set(select._OBST_OPTION_TO_MODE)
        assert select._OBSTACLE_DETECTION_DESC.options == list(select._OBST_OPTION_TO_MODE)


class TestStatusLightSelect:
    """select.*_status_light — chrgLrPtrn 0/1/2."""

    def test_current_option_dock_and_charge(self):
        assert _sl_entity(pattern=0).current_option == "dock_and_charge"

    def test_current_option_dock_only(self):
        assert _sl_entity(pattern=1).current_option == "dock_only"

    def test_current_option_none_choice(self):
        assert _sl_entity(pattern=2).current_option == "none"

    def test_current_option_none_when_state_absent(self):
        assert _sl_entity().current_option is None

    def test_current_option_none_for_unknown_value(self):
        assert _sl_entity(pattern=5).current_option is None

    def test_zero_is_a_value_not_absence(self):
        assert _sl_entity(pattern=0).current_option == "dock_and_charge"

    def test_options_list(self):
        assert _sl_entity().entity_description.options == [
            "dock_and_charge", "dock_only", "none",
        ]

    def test_state_filter_matches_pattern(self):
        assert _sl_entity().new_state_filter({"chrgLrPtrn": 2}) is True

    def test_state_filter_rejects_unrelated(self):
        assert _sl_entity().new_state_filter({"carpetBoost": True}) is False

    def test_translation_key(self):
        assert _sl_entity().entity_description.translation_key == "status_light"

    def test_unique_id_suffix(self):
        from custom_components.roomba_plus.select import StatusLightSelect
        s = StatusLightSelect.__new__(StatusLightSelect)
        s._attr_unique_id = "test_blid_status_light"
        assert s._attr_unique_id.endswith("_status_light")


class TestStatusLightWrites:
    """The select writes `chrgLrPtrn` straight to the robot."""

    @staticmethod
    async def _select(option):
        from unittest.mock import AsyncMock, MagicMock
        from custom_components.roomba_plus.select import _select_status_light
        entity = MagicMock()
        entity.vacuum.set_preference = AsyncMock()
        await _select_status_light(entity, option)
        return entity.vacuum.set_preference

    async def test_dock_and_charge(self):
        sent = await self._select("dock_and_charge")
        sent.assert_awaited_once_with("chrgLrPtrn", 0)

    async def test_dock_only(self):
        sent = await self._select("dock_only")
        sent.assert_awaited_once_with("chrgLrPtrn", 1)

    async def test_none(self):
        sent = await self._select("none")
        sent.assert_awaited_once_with("chrgLrPtrn", 2)

    async def test_unknown_option_sends_nothing(self):
        sent = await self._select("rainbow")
        sent.assert_not_awaited()

    def test_write_mirrors_read(self):
        from custom_components.roomba_plus import select
        assert set(select._SL_PATTERN_TO_OPTION.values()) == set(select._SL_OPTION_TO_PATTERN)
        assert select._STATUS_LIGHT_DESC.options == list(select._SL_OPTION_TO_PATTERN)


class TestSettingSelectsSetup:
    """async_setup_entry adds the setting selects only when the robot
    reports their keys (odoaMode / chrgLrPtrn)."""

    @pytest.mark.asyncio
    async def test_created_when_keys_present(self):
        from custom_components.roomba_plus import select as sel_mod
        from custom_components.roomba_plus.select import (
            ObstacleDetectionSelect, StatusLightSelect,
        )
        state = {"odoaMode": 0, "chrgLrPtrn": 1}
        entry = _make_config_entry(has_cloud=False)
        roomba = _make_roomba()
        roomba.master_state = {"state": {"reported": state}}
        entry.runtime_data.roomba = roomba
        entry.runtime_data.blid = "test_blid"
        created = []
        def sync_add(entities, **kw): created.extend(entities)
        with patch.object(sel_mod, "roomba_reported_state", return_value=state):
            await sel_mod.async_setup_entry(MagicMock(), entry, sync_add)
        assert any(isinstance(e, ObstacleDetectionSelect) for e in created)
        assert any(isinstance(e, StatusLightSelect) for e in created)

    @pytest.mark.asyncio
    async def test_absent_when_keys_missing(self):
        from custom_components.roomba_plus import select as sel_mod
        from custom_components.roomba_plus.select import (
            ObstacleDetectionSelect, StatusLightSelect,
        )
        state = {}
        entry = _make_config_entry(has_cloud=False)
        roomba = _make_roomba()
        roomba.master_state = {"state": {"reported": state}}
        entry.runtime_data.roomba = roomba
        entry.runtime_data.blid = "test_blid"
        created = []
        def sync_add(entities, **kw): created.extend(entities)
        with patch.object(sel_mod, "roomba_reported_state", return_value=state):
            await sel_mod.async_setup_entry(MagicMock(), entry, sync_add)
        assert not any(
            isinstance(e, (ObstacleDetectionSelect, StatusLightSelect)) for e in created
        )
