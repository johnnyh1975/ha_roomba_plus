"""v3.4.0 TODO — tests for zone_naming.py's collect_region_ids()/
unlabelled_zone_ids(), extracted from select.py's SmartZoneSelect.

The behaviour itself (via SmartZoneSelect's public interface) is
already covered in test_select.py; this file targets the extracted
pure functions directly since todo.py will call them without going
through any entity at all.
"""
from __future__ import annotations

from custom_components.roomba_plus.zone_naming import (
    collect_region_ids,
    unlabelled_zone_ids,
)


class TestCollectRegionIds:
    def test_from_clean_schedule2(self):
        state = {
            "cleanSchedule2": [
                {"cmd": {"regions": [{"rid": "7", "type": "rid"}]}},
            ],
        }
        assert collect_region_ids(state, {}) == ["7"]

    def test_from_last_command(self):
        state = {"lastCommand": {"regions": [{"region_id": "9", "type": "rid"}]}}
        assert collect_region_ids(state, {}) == ["9"]

    def test_from_persisted_discovered_zone_ids(self):
        options = {"discovered_zone_ids": ["3"]}
        assert collect_region_ids({}, options) == ["3"]

    def test_merges_and_dedupes_all_three_sources(self):
        state = {
            "cleanSchedule2": [{"cmd": {"regions": [{"rid": "7"}]}}],
            "lastCommand": {"regions": [{"rid": "7"}, {"rid": "9"}]},
        }
        options = {"discovered_zone_ids": ["9", "12"]}
        assert collect_region_ids(state, options) == ["7", "9", "12"]

    def test_plain_string_region_format(self):
        """Some firmware sends regions as plain strings, not dicts —
        extract_region_id() must handle both (const.py's own contract)."""
        state = {"lastCommand": {"regions": ["19", "21"]}}
        assert collect_region_ids(state, {}) == ["19", "21"]

    def test_empty_everything_returns_empty(self):
        assert collect_region_ids({}, {}) == []

    def test_sort_order_is_zero_padded_numeric(self):
        """zfill(4) sort key: '9' before '12' as numbers, not '12' before
        '9' as plain strings."""
        options = {"discovered_zone_ids": ["12", "9", "3"]}
        assert collect_region_ids({}, options) == ["3", "9", "12"]


class TestUnlabelledZoneIds:
    def test_all_unlabelled_when_no_names_at_all(self):
        options = {"discovered_zone_ids": ["7", "9"]}
        assert unlabelled_zone_ids({}, options) == ["7", "9"]

    def test_smart_zone_data_excludes_from_unlabelled(self):
        options = {
            "discovered_zone_ids": ["7", "9"],
            "smart_zone_data": {"7": {"name": "Kitchen"}},
        }
        assert unlabelled_zone_ids({}, options) == ["9"]

    def test_legacy_smart_zone_labels_also_excludes(self):
        """Legacy fallback — existing installs with only smart_zone_labels
        (pre-smart_zone_data) must not be re-prompted."""
        options = {
            "discovered_zone_ids": ["7", "9"],
            "smart_zone_labels": {"7": "Kitchen"},
        }
        assert unlabelled_zone_ids({}, options) == ["9"]

    def test_hidden_zones_excluded_from_unlabelled(self):
        """A user who chose to hide a zone should not be prompted to
        name it — matches the smart_zones_need_naming repair issue's
        own exclusion."""
        from custom_components.roomba_plus.const import CONF_SMART_ZONE_HIDDEN
        options = {
            "discovered_zone_ids": ["7", "9"],
            CONF_SMART_ZONE_HIDDEN: ["9"],
        }
        assert unlabelled_zone_ids({}, options) == ["7"]

    def test_all_labelled_returns_empty(self):
        options = {
            "discovered_zone_ids": ["7", "9"],
            "smart_zone_data": {"7": {"name": "Kitchen"}, "9": {"name": "Hall"}},
        }
        assert unlabelled_zone_ids({}, options) == []

    def test_no_zones_at_all_returns_empty(self):
        assert unlabelled_zone_ids({}, {}) == []


class TestMalformedInputResilience:
    """v3.4.0 bug hunt — every field here is untrusted MQTT/options
    data. Two distinct failure classes found: malformed shapes
    (entries that aren't dicts, non-list "regions") and — more subtly
    — options with an EXPLICIT None value under a key, which
    dict.get(key, default) does not guard against (only a missing key
    does). This is the exact dict.get() pitfall already documented as
    a standing lesson elsewhere in this project; it recurred here."""

    def test_clean_schedule2_entries_not_dicts(self):
        state = {"cleanSchedule2": ["garbage", 123, None]}
        assert collect_region_ids(state, {}) == []
        assert unlabelled_zone_ids(state, {}) == []

    def test_cmd_is_not_a_dict(self):
        state = {"cleanSchedule2": [{"cmd": "garbage"}]}
        assert collect_region_ids(state, {}) == []

    def test_cmd_regions_not_a_list(self):
        state = {"cleanSchedule2": [{"cmd": {"regions": "not_a_list"}}]}
        assert collect_region_ids(state, {}) == []

    def test_last_command_is_not_a_dict(self):
        state = {"lastCommand": "garbage"}
        assert collect_region_ids(state, {}) == []

    def test_last_command_regions_is_none(self):
        state = {"lastCommand": {"regions": None}}
        assert collect_region_ids(state, {}) == []

    def test_clean_schedule2_is_explicit_none(self):
        assert collect_region_ids({"cleanSchedule2": None}, {}) == []

    def test_discovered_zone_ids_explicit_none_in_options(self):
        """The key exists with value None — dict.get(key, []) would
        return None here, not the default []."""
        options = {"discovered_zone_ids": None}
        assert collect_region_ids({}, options) == []

    def test_discovered_zone_ids_not_a_list(self):
        options = {"discovered_zone_ids": "not_a_list"}
        assert collect_region_ids({}, options) == []

    def test_smart_zone_data_explicit_none_in_options(self):
        options = {"discovered_zone_ids": ["7"], "smart_zone_data": None}
        assert unlabelled_zone_ids({}, options) == ["7"]

    def test_smart_zone_labels_explicit_none_in_options(self):
        options = {"discovered_zone_ids": ["7"], "smart_zone_labels": None}
        assert unlabelled_zone_ids({}, options) == ["7"]

    def test_hidden_ids_explicit_none_in_options(self):
        from custom_components.roomba_plus.const import CONF_SMART_ZONE_HIDDEN
        options = {"discovered_zone_ids": ["7"], CONF_SMART_ZONE_HIDDEN: None}
        assert unlabelled_zone_ids({}, options) == ["7"]

    def test_all_none_options_at_once(self):
        """The realistic worst case: every optional options key present
        but explicitly None (e.g. after a corrupted/partial write)."""
        from custom_components.roomba_plus.const import CONF_SMART_ZONE_HIDDEN
        options = {
            "discovered_zone_ids": None,
            "smart_zone_data": None,
            "smart_zone_labels": None,
            CONF_SMART_ZONE_HIDDEN: None,
        }
        assert collect_region_ids({}, options) == []
        assert unlabelled_zone_ids({}, options) == []


class TestRoomDisplayName:
    """4.2.20 (I12) — the map attribute's name chain is the select's."""

    def _name(self, rid, cloud, options):
        from custom_components.roomba_plus.zone_naming import room_display_name
        return room_display_name(rid, cloud, options)

    def test_alias_first(self):
        from custom_components.roomba_plus.const import CONF_SMART_ZONE_ALIASES
        assert self._name("3", "Kitchen", {CONF_SMART_ZONE_ALIASES: {"3": "Cooking"}}) == "Cooking"

    def test_cloud_name_next(self):
        assert self._name("3", "Kitchen", {}) == "Kitchen"

    def test_the_id_as_cloud_name_is_no_name(self):
        """rid_to_name() falls back to the id; that must not become the name."""
        assert self._name("3", "3", {}) == "Zone 3"
        assert self._name("3", "", {}) == "Zone 3"

    def test_typed_name_then_legacy_label(self):
        assert self._name("3", None, {"smart_zone_data": {"3": {"name": "Hall"}}}) == "Hall"
        assert self._name("3", None, {"smart_zone_labels": {"3": "Den"}}) == "Den"

    def test_matches_the_select_chain(self):
        """Same answer as resolve_zone_name() for the same inputs."""
        from custom_components.roomba_plus.const import CONF_SMART_ZONE_ALIASES
        from custom_components.roomba_plus.zone_naming import resolve_zone_name
        options = {
            CONF_SMART_ZONE_ALIASES: {"1": "A"},
            "smart_zone_data": {"2": {"name": "B"}},
            "smart_zone_labels": {"4": "D"},
        }
        for rid, cloud in (("1", "x"), ("2", None), ("3", "C"), ("4", None), ("5", None)):
            local = options["smart_zone_data"].get(rid, {}).get("name")
            expected = resolve_zone_name(
                rid, options[CONF_SMART_ZONE_ALIASES], cloud, local, options["smart_zone_labels"]
            )
            assert self._name(rid, cloud, options) == expected


# ── Properties (Hypothesis; "ci" 200 examples, "nightly" 20 000) ────────

from hypothesis import given, strategies as st  # noqa: E402

from tests.robot_maps import rooms_of, zones_of  # noqa: E402
from custom_components.roomba_plus.const import (  # noqa: E402
    CONF_SMART_ZONE_ALIASES,
    CONF_SMART_ZONE_HIDDEN,
)
from custom_components.roomba_plus.zone_naming import (  # noqa: E402
    classic_region_names,
    room_display_name,
)

_IDS = ("1", "4", "12", "21")
_NAMES = st.sampled_from(("", "Kitchen", "Kuchnia", "Hall", "Zone 4", "12"))
_region = st.fixed_dictionaries({"id": st.sampled_from(_IDS), "name": _NAMES})
_zone = st.fixed_dictionaries({"id": st.sampled_from(_IDS), "name": _NAMES})


@st.composite
def _options(draw):
    by_id = lambda values: st.dictionaries(st.sampled_from(_IDS), values, max_size=3)  # noqa: E731
    return {
        CONF_SMART_ZONE_ALIASES: draw(by_id(st.sampled_from(("Office", "Kids")))),
        CONF_SMART_ZONE_HIDDEN: draw(st.lists(st.sampled_from(_IDS), max_size=2)),
        "smart_zone_labels": draw(by_id(st.sampled_from(("Old label",)))),
        "smart_zone_data": draw(by_id(st.fixed_dictionaries({"name": _NAMES}))),
    }


# #292 and I12: the room select, `clean_room`, `get_rooms` and the
# map's `rooms` attribute name a room the same way, for any options.
@given(regions=st.lists(_region, max_size=4), zones=st.lists(_zone, max_size=2), options=_options())
def test_each_shown_room_has_a_name_and_no_hidden_one_is_shown(regions, zones, options):
    named = classic_region_names(rooms_of(regions), zones_of(zones), options)

    hidden = set(options[CONF_SMART_ZONE_HIDDEN])
    rooms = {r["id"] for r in regions}
    assert all(name for _rid, name, _kind in named)
    # A number a room has is the room's to hide; the zone of it stays.
    assert not {rid for rid, _name, kind in named
                if kind == "rid" or rid not in rooms} & hidden
    assert len(named) == sum(1 for r in regions if r["id"] not in hidden) + sum(
        1 for z in zones if z["id"] in rooms or z["id"] not in hidden)


# A setting under a number a room has is the room's: a zone of that
# number goes by the account's name, or "Zone N" (@FJSoninC).
@given(regions=st.lists(_region, max_size=4), zones=st.lists(_zone, max_size=2), options=_options())
def test_a_zone_takes_nothing_set_for_a_room(regions, zones, options):
    rooms = {r["id"] for r in regions}
    shown = [(rid, name) for rid, name, kind in classic_region_names(rooms_of(regions), zones_of(zones), options)
             if kind == "zid" and rid in rooms]

    assert shown == [(z["id"], z["name"] if z["name"] not in ("", z["id"])
                      else f"Zone {z['id']}") for z in zones if z["id"] in rooms]

@given(regions=st.lists(_region, max_size=4), options=_options())
def test_the_alias_always_wins(regions, options):
    aliases = options[CONF_SMART_ZONE_ALIASES]

    for rid, name, _kind in classic_region_names(rooms_of(regions), [], options):
        if rid in aliases:
            assert name == aliases[rid]

@given(regions=st.lists(_region, max_size=4), options=_options())
def test_the_select_and_the_map_attribute_agree(regions, options):
    """room_display_name() is what the map's `rooms` attribute
    carries; a region whose account name is its own id has no name
    there, and none in the select either."""
    for (rid, name, _kind), region in zip(
        classic_region_names(rooms_of(regions), [], options),
        [r for r in regions if r["id"] not in set(options[CONF_SMART_ZONE_HIDDEN])],
        strict=True,
    ):
        assert name == room_display_name(rid, region["name"] or None, options)


class TestARoomNamedItsOwnIdIsUnnamed:
    """Found by test_the_select_and_the_map_attribute_agree: a region
    whose account name is its own id was "12" in the select and "Zone 12"
    in the map's `rooms` attribute, so the card could not match one to
    the other (I12)."""

    def test_the_select_says_zone_12_as_the_map_does(self):
        options = {CONF_SMART_ZONE_ALIASES: {}, CONF_SMART_ZONE_HIDDEN: [],
                   "smart_zone_labels": {}, "smart_zone_data": {}}

        assert classic_region_names(rooms_of([{"id": "12", "name": "12"}]), [], options) == [
            ("12", "Zone 12", "rid"),
        ]
        assert room_display_name("12", "12", options) == "Zone 12"


class TestARoomsSettingsStayWithTheRoom:
    """Room 4 and zone 4 can share a number on one map (@FJSoninC, j7+).
    Zone management lists rooms, so its alias, its "hidden" and the
    name typed for a region are the room's: they reached the zone of the
    same number too, which was then named like the room or vanished
    with it."""

    _REGIONS = rooms_of([{"id": "4", "name": "Kuchnia"}])
    _ZONES = zones_of([{"id": "4", "name": "Rug"}])

    @staticmethod
    def _options(**changed):
        return {CONF_SMART_ZONE_ALIASES: {}, CONF_SMART_ZONE_HIDDEN: [],
                "smart_zone_labels": {}, "smart_zone_data": {}, **changed}

    def test_the_room_s_alias_names_the_room_only(self):
        options = self._options(**{CONF_SMART_ZONE_ALIASES: {"4": "Küche"}})

        assert classic_region_names(self._REGIONS, self._ZONES, options) == [
            ("4", "Küche", "rid"), ("4", "Rug", "zid"),
        ]

    def test_hiding_the_room_leaves_the_zone(self):
        options = self._options(**{CONF_SMART_ZONE_HIDDEN: ["4"]})

        assert classic_region_names(self._REGIONS, self._ZONES, options) == [
            ("4", "Rug", "zid"),
        ]

    def test_an_unnamed_zone_takes_no_room_s_name(self):
        options = self._options(
            smart_zone_data={"4": {"name": "Kitchen"}}, smart_zone_labels={"4": "Old"})

        assert classic_region_names(self._REGIONS, zones_of([{"id": "4"}]), options) == [
            ("4", "Kuchnia", "rid"), ("4", "Zone 4", "zid"),
        ]

    def test_a_zone_no_room_shares_a_number_with_keeps_its_settings(self):
        """The rename `clean_zone` answers to (TestCleanZoneOnClassic)."""
        options = self._options(**{CONF_SMART_ZONE_ALIASES: {"31": "Tisch"},
                                   CONF_SMART_ZONE_HIDDEN: ["30"]})
        zones = zones_of([{"id": "30", "name": "Toilette"}, {"id": "31", "name": "Esstisch"}])

        assert classic_region_names(self._REGIONS, zones, options) == [
            ("4", "Kuchnia", "rid"), ("31", "Tisch", "zid"),
        ]
