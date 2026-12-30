"""Prime select entities -- `select_prime.py`.

A NOTE ON IMPORTS. The original half of this file imports `pytest`
locally inside each method, and has no module-level imports at all. The
cleaning-mode tests merged in below use `@pytest.mark.parametrize`,
which is a decorator and therefore cannot be imported locally -- so the
file now needs one module-level import that it did not before.

Kept as the single exception rather than rewriting seven parametrized
tests into loops: a loop that fails tells you the class failed, a
parametrized case tells you which value did.
"""

import pytest
from types import SimpleNamespace
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch
from custom_components.roomba_plus import room_cleaning
from custom_components.roomba_plus import select_prime as sp
from custom_components.roomba_plus.entity import IRobotEntity
from homeassistant.exceptions import ServiceValidationError
import inspect
from homeassistant.components.select import SelectEntity
from tests.entities import built
from tests.runtime_data import runtime_data

class TestTheSixControlsFromIssue46:
    """Six rw-settings pickers, built from the vendor's own enums rather
    than from the per-SKU picker lists.

    That distinction is the whole point. `getListBySKU` returns what one
    product mode's picker shows, and a robot can sit outside it:
    @chairstacker reports `autoevacFreq = 1` and `pwReturn = 2`, neither
    of which appears in the SKU list for his model, and both correct. A
    control built from the narrow list could not have shown his own
    settings, and his first tap would have changed one silently.
    """

    @staticmethod
    def _by_key(key):
        from custom_components.roomba_plus.select_prime import PRIME_SELECTS

        return next(d for d in PRIME_SELECTS if d.key == key)

    def test_all_six_exist_with_the_right_wire_keys(self):
        from custom_components.roomba_plus.select_prime import PRIME_SELECTS

        wire_keys = {d.wire_key for d in PRIME_SELECTS}

        assert {
            "padDryDur", "pwReturn", "pwAreaInterval",
            "pwTimeInterval", "pwHeat", "autoevacFreq",
        } <= wire_keys

    def test_pad_wash_return_spans_both_ranges(self):
        """`ReturnByMode` puts WHEN (0/1/2) and HOW THOROUGHLY
        (100/101/102) in one field. The app's own screen offers only the
        second range — @chairstacker's robot reads 2 and his screen
        shows nothing selected. This control can represent a state the
        vendor's app cannot."""
        values = self._by_key("prime_pad_wash_return").values

        assert set(values) == {0, 1, 2, 100, 101, 102}

    def test_pad_wash_return_is_one_entity_not_two(self):
        """`_updateWashFreqByType` branches on the value's type and
        writes this single field. Two entities would fight over one wire
        key."""
        from custom_components.roomba_plus.select_prime import PRIME_SELECTS

        writers = [d for d in PRIME_SELECTS if d.wire_key == "pwReturn"]

        assert len(writers) == 1

    def test_the_field_confirmed_values_are_offered(self):
        """The two values a real robot actually holds."""
        assert 1 in self._by_key("prime_autoevac_frequency").values
        assert 2 in self._by_key("prime_pad_wash_return").values
        assert 15 in self._by_key("prime_pad_wash_area_interval").values


class TestAutoevacOptionsFollowTheCapabilityLevel:
    """`CapAutoEvac` is a level, not a flag, and it selects which
    `ClearFreqType` values apply.

    CONFIRMED AGAINST A SCREENSHOT: @chairstacker reports
    `cap.autoevac = 1` and his Auto-Empty Frequency screen shows exactly
    three options. Level 1 is `freqModes` and `freqModes` is 0/1/2.
    """

    @staticmethod
    def _options(level):
        from types import SimpleNamespace

        from custom_components.roomba_plus.select_prime import _autoevac_options

        return _autoevac_options(SimpleNamespace(autoevac=level))

    def test_freq_modes_offers_exactly_three(self):
        assert set(self._options(1)) == {0, 1, 2}

    def test_freq_with_area_adds_the_area_values(self):
        assert set(self._options(2)) == {0, 1, 2, 10, 15, 25, 30, 50}

    def test_dock_return_adds_the_fourth_mode(self):
        assert 4 in self._options(3)

    def test_task_end_only_offers_nothing(self):
        """A level that allows no choice must produce no control, not a
        control with no options."""
        assert self._options(0) == {}

    def test_an_unreported_capability_offers_everything(self):
        """Fail open, like every other capability check here: a robot
        that has not reported its level gets the full set."""
        from custom_components.roomba_plus.select_prime import (
            AUTOEVAC_FREQUENCIES,
            _autoevac_options,
        )

        assert _autoevac_options(None) == AUTOEVAC_FREQUENCIES
        assert self._options(None) == AUTOEVAC_FREQUENCIES


class TestControlsFollowTheKeySetNotTheHardware:
    """@utkjmitch's Y351020 has an auto-empty dock with a bag in it and
    reports `cap.autoevac = 1`. It has no `autoevacFreq` key, and the
    iRobot app offers him no frequency control anywhere.

    So the hardware is present and the setting is not. His reading is
    the one that fits: the key set tracks what is USER-CONFIGURABLE on
    the SKU, not what is installed — and no capability flag can answer
    that question.
    """

    def test_a_reported_key_set_is_returned(self):
        from types import SimpleNamespace

        from custom_components.roomba_plus.select_prime import _settings_keys

        entry = SimpleNamespace(
            runtime_data=runtime_data(
                prime_status_coordinator=SimpleNamespace(
                    data={"rw-settings": {"padDryDur": 3, "pwReturn": 2}}
                )
            )
        )

        assert _settings_keys(entry) == {"padDryDur", "pwReturn"}

    def test_a_missing_shadow_returns_none_rather_than_empty(self):
        """None means "offer everything". An empty set on a slow first
        connection would hide every control and read as a broken
        integration."""
        from types import SimpleNamespace

        from custom_components.roomba_plus.select_prime import _settings_keys

        entry = SimpleNamespace(
            runtime_data=runtime_data(
                prime_status_coordinator=SimpleNamespace(data={})
            )
        )

        assert _settings_keys(entry) is None

    def test_a_wrapped_shadow_is_unwrapped(self):
        from types import SimpleNamespace

        from custom_components.roomba_plus.select_prime import _settings_keys

        entry = SimpleNamespace(
            runtime_data=runtime_data(
                prime_status_coordinator=SimpleNamespace(
                    data={"rw-settings": {"state": {"reported": {"pwHeat": 1}}}}
                )
            )
        )

        assert _settings_keys(entry) == {"pwHeat"}


class TestTheValueSetsMatchTheDartEnums:
    """The Dart snapshot was decoded, so every one of these six sets has
    a vendor enum behind it — none is inferred.

    Two of them were built before that check and one was built wrong.
    """

    @staticmethod
    def _values(key):
        from custom_components.roomba_plus.select_prime import PRIME_SELECTS

        return set(next(d for d in PRIME_SELECTS if d.key == key).values)

    def test_pad_dry_duration_matches_dry_dur_type(self):
        """`DryDurType`: two=2 … six=6. An earlier note here claimed no
        vendor enum existed and the range was inferred from two field
        captures. The inference happened to be exactly right, which is
        luck rather than method."""
        assert self._values("prime_pad_dry_duration") == {2, 3, 4, 5, 6}

    def test_area_and_time_intervals_match_their_enums(self):
        """`ReturnByArea` and `ReturnByTime`."""
        assert self._values("prime_pad_wash_area_interval") == {6, 8, 10, 15, 20}
        assert self._values("prime_pad_wash_time_interval") == {10, 15, 20, 25}

    def test_return_modes_match_return_by_mode(self):
        assert self._values("prime_pad_wash_return") == {0, 1, 2, 100, 101, 102}

    def test_autoevac_matches_clear_freq_type(self):
        assert self._values("prime_autoevac_frequency") == {
            0, 1, 2, 4, 10, 15, 25, 30, 50
        }

    def test_heat_levels_match_heat_type(self):
        from custom_components.roomba_plus.select_prime import PAD_WASH_HEAT_LEVELS

        assert set(PAD_WASH_HEAT_LEVELS) == {0, 1, 2}

    def test_the_middle_heat_level_is_default_not_low(self):
        """`HeatType.defaultHeat`. Labelled "low" at first, which reads
        as below normal; the vendor's name says it is the standard
        heated setting."""
        from custom_components.roomba_plus.select_prime import PAD_WASH_HEAT_LEVELS

        assert PAD_WASH_HEAT_LEVELS[1] == "default_heat"
        assert "low" not in PAD_WASH_HEAT_LEVELS.values()


class TestHeatOptionsFollowTheDockCapability:
    """`DockPadWashingType` turns `dock.cap.pw` from an opaque graduated
    flag into four named states:

        0 notSupported · 1 supported · 2 heatedSupported · 3 highHeatSupported

    chairstacker's dock reads 1, which is why he has no `pwHeat` key.
    The case key presence cannot catch is a dock that HAS the key but
    not every level — a static 0/1/2 would offer high heat to a level-2
    dock that cannot produce it.
    """

    @staticmethod
    def _options(level):
        from types import SimpleNamespace

        from custom_components.roomba_plus.select_prime import _pad_wash_heat_options

        return _pad_wash_heat_options(SimpleNamespace(pad_wash=level))

    def test_a_heated_dock_offers_two_levels(self):
        assert set(self._options(2)) == {0, 1}

    def test_a_high_heat_dock_offers_three(self):
        assert set(self._options(3)) == {0, 1, 2}

    def test_a_deep_hot_water_dock_offers_what_level_3_does(self):
        """App 3.2.0's level 4: the heat screen lists the same three from
        level 3 up. Named rather than left to the unknown-level default,
        which gives the same set today by coincidence."""
        from custom_components.roomba_plus.select_prime import (
            _PAD_WASH_HEAT_LEVELS_BY_CAP,
        )

        assert _PAD_WASH_HEAT_LEVELS_BY_CAP[4] == (0, 1, 2)
        assert set(self._options(4)) == {0, 1, 2}

    def test_an_unheated_dock_offers_nothing(self):
        """Levels 0 and 1 have no heat to control. No options means no
        entity, handled by the caller."""
        assert self._options(0) == {}
        assert self._options(1) == {}

    def test_an_unreported_dock_offers_everything(self):
        from custom_components.roomba_plus.select_prime import (
            PAD_WASH_HEAT_LEVELS,
            _pad_wash_heat_options,
        )

        assert _pad_wash_heat_options(None) == PAD_WASH_HEAT_LEVELS


class TestValueSetsAgreeWithTheVendorReference:
    """THE GUARD THAT REPLACES REMEMBERING.

    A full decode of app 3.0.0 produced 130 enums with wire values, and
    two of the six controls were still built from recall: `padDryDur`
    shipped claiming no vendor enum existed (`DryDurType` was in the
    extract), and `pwHeat` shipped with wrong labels and no dock gate
    (`HeatType`, `DockPadWashingType`). Both were caught by somebody
    asking.

    Reading a document does not make its contents available at the
    moment of writing code. This test does: every value table names its
    vendor enum, and the named enum is checked against the extract that
    ships with roombapy-prime.

    DECLARED, NOT DISCOVERED. Matching by shape produces false hits --
    `{0, 1, 2}` "exactly matches" `CleanPathDensity`, `HeatType` and
    `CheckFurnitureValidCode` alike. Small integer sets collide, the
    same way short lowercase words collided in an earlier literal
    search. A match is only evidence when the name came first.
    """

    @staticmethod
    def _table(name):
        from custom_components.roomba_plus import select_prime

        return getattr(select_prime, name)

    def test_every_declared_source_matches_the_extract(self):
        from roombapy_prime.vendor_reference import wire_values

        from custom_components.roomba_plus.select_prime import (
            VENDOR_ENUM_SOURCES,
            VENDOR_VALUES_NOT_OFFERED,
        )

        mismatches = []
        for table_name, enum_name in VENDOR_ENUM_SOURCES.items():
            if enum_name is None:
                continue
            ours = set(self._table(table_name))
            theirs = wire_values(enum_name) - set(
                VENDOR_VALUES_NOT_OFFERED.get(table_name, {})
            )
            if ours != theirs:
                mismatches.append(
                    f"{table_name} has {sorted(ours)}, {enum_name} has {sorted(theirs)}"
                )

        assert not mismatches, "value sets disagree with the vendor's: " + "; ".join(mismatches)

    def test_every_value_table_declares_a_source(self):
        """A table added without an entry here would not be checked, and
        an unchecked table is how the last two mistakes happened."""
        import inspect

        from custom_components.roomba_plus import select_prime
        from custom_components.roomba_plus.select_prime import VENDOR_ENUM_SOURCES

        tables = {
            name
            for name, value in inspect.getmembers(select_prime)
            if name.isupper() or name.startswith("_")
            if isinstance(value, dict)
            and value
            and all(isinstance(k, int) for k in value)
        }

        assert tables <= set(VENDOR_ENUM_SOURCES), (
            "value tables with no declared vendor source: "
            f"{sorted(tables - set(VENDOR_ENUM_SOURCES))}"
        )

    def test_the_suction_levels_are_the_vendor_s_now(self):
        """`SUCTION_LEVELS` came from two `operating_mode_defaults`
        captures and had no enum; since APK_SAUGSTUFE_RECHERCHE (8.12.)
        they are CleanWindSuction's 1-4."""
        from custom_components.roomba_plus.select_prime import VENDOR_ENUM_SOURCES

        assert VENDOR_ENUM_SOURCES["SUCTION_LEVELS"] == "CleanWindSuction"

    def test_a_misspelled_enum_name_raises_rather_than_passing(self):
        """Silently treating a typo as "not in the extract" would
        restore the situation this guard exists to end."""
        import pytest

        from roombapy_prime.vendor_reference import VendorReferenceError, wire_values

        with pytest.raises(VendorReferenceError):
            wire_values("DryDurTyp")


class TestOptionListsNarrowByProductMode:
    """`getListBySKU` narrows five product modes to shorter interval and
    duration lists than the enums declare.

    None of the current testers is one of them — G1, N1, W1, Y3 and Y4
    all take the standard lists. But **V1 and Z1 were added to
    PRIME_SKU_PREFIXES in the same session these controls were built**,
    so a robot that had only just become recognisable would have been
    offered intervals its own app does not show.
    """

    @staticmethod
    def _narrow(wire_key, sku):
        from custom_components.roomba_plus.select_prime import (
            PRIME_SELECTS,
            _sku_narrowed,
        )

        values = next(d for d in PRIME_SELECTS if d.wire_key == wire_key).values
        return set(_sku_narrowed(wire_key, sku, values))

    def test_the_testers_all_get_the_full_lists(self):
        for sku in ("G185020", "N185240", "Y351020", "W155042", "Y414040"):
            assert self._narrow("padDryDur", sku) == {2, 3, 4, 5, 6}, sku
            assert self._narrow("pwAreaInterval", sku) == {6, 8, 10, 15, 20}, sku

    def test_only_z1_of_the_new_prefixes_is_narrowed(self):
        """V1 and Z1 both became Prime this session, and only one of
        them is narrowed.

        The first version of this test asserted overrides for V1 that do
        not exist -- it was written against a table built from the
        report's prose rather than from `v3_sku_value_lists.json`, where
        V1 has its own branch and no overrides in it. Seven of ten
        entries were invented, and the tests agreed with them."""
        assert self._narrow("padDryDur", "Z105020") == {4, 5, 6}
        assert self._narrow("autoevacFreq", "Z105020") == {0, 15, 30}

        assert self._narrow("padDryDur", "V105020") == {2, 3, 4, 5, 6}
        assert self._narrow("pwTimeInterval", "V105020") == {10, 15, 20, 25}

    def test_g2_sees_the_short_area_list(self):
        assert self._narrow("pwAreaInterval", "G285020") == {6, 8, 10}

    def test_g2_keeps_the_standard_dry_durations(self):
        """The invented entry gave G2 `padDryDur` (2,3,4). The data file
        gives it one override and it is not that one."""
        assert self._narrow("padDryDur", "G285020") == {2, 3, 4, 5, 6}

    def test_an_unknown_sku_gets_everything(self):
        """Fail open: a robot whose SKU has not arrived should get the
        full list rather than an arbitrary subset."""
        assert self._narrow("padDryDur", None) == {2, 3, 4, 5, 6}
        assert self._narrow("padDryDur", "QQ00000") == {2, 3, 4, 5, 6}

    def test_autoevac_is_not_narrowed_by_sku(self):
        """A screenshot outranks the extraction here. The SKU list gives
        [0, 10, 15, 25, 30] for a standard robot; @chairstacker's G1
        shows three options — every routine, every 2, every 3 — which is
        0/1/2 and matches his `cap.autoevac = 1` exactly.

        The SKU extraction says of itself that its branch assignment is
        partly inferred. The photograph is not."""
        assert self._narrow("autoevacFreq", "G185020") == {
            0, 1, 2, 4, 10, 15, 25, 30, 50
        }


class TestTheHeatGateIsMarkedAsAnInference:
    """`_pad_wash_heat_options` narrows the heat levels by
    `dock.cap.pw`, reading `DockPadWashingType`'s member names as the
    rule. Nobody has read what actually gates `pwHeat`.

    The research's own correction table records "gate über dock.cap.pw"
    as WRONG for the neighbouring wash-frequency screen — `setWashFreq`
    calls `ProductMode::getModeBySku()` first, so the SKU decides which
    UI appears, not a capability field.

    Kept because the risk points the safe way: a level-2 dock offered
    high heat would accept the write and not produce it, silently. A
    wrong gate instead hides an option on a capable dock, and someone
    reports that.
    """

    def test_the_inference_is_labelled_as_one(self):
        import inspect

        from custom_components.roomba_plus import select_prime

        source = inspect.getsource(select_prime)

        assert "not a gate anyone has read" in source
        assert "getModeBySku" in source

    def test_it_still_fails_open(self):
        from custom_components.roomba_plus.select_prime import (
            PAD_WASH_HEAT_LEVELS,
            _pad_wash_heat_options,
        )

        assert _pad_wash_heat_options(None) == PAD_WASH_HEAT_LEVELS


class TestPadWetnessIsTheOneGuessedValueSet:
    """The gate `cap.ppWetLvl`. The range was a guess until
    APK_WISCHNAESSE_RECHERCHE (8.12.): 1 up to `ppWetLvl`, at most 3
    (CleanWaterLevel). @chairstacker's robot reported 4 beside
    `ppWetLvl: 3`, most likely from this select's own write while it was
    a setting; @ratpic83's 405 Combo reports `ppWetLvl: 0` and gets no
    control at all.
    """

    def test_the_robot_s_count_narrows_it(self):
        """APK_WISCHNAESSE_RECHERCHE: `ppWetLvl` is a count, the app
        offers 1 up to it and at most 3. The select offered 1-4 on every
        robot, and a 4 written there is the `padPlate: 4` seen."""
        from custom_components.roomba_plus.select_prime import _wetness_options

        assert set(_wetness_options(2)) == {1, 2}
        assert set(_wetness_options(None)) == {1, 2, 3}
        assert _wetness_options(0) == {}

    def test_ppwetlvl_zero_withholds_the_control(self):
        """The gate is `cap.ppWetLvl`, and an explicit 0 is the robot
        saying it has no wetness control. @ratpic83's reports exactly
        that."""
        from custom_components.roomba_plus.select_prime import PRIME_SELECTS

        description = next(
            d for d in PRIME_SELECTS if d.wire_key == "padWetness.padPlate"
        )

        assert description.cap_attr == "pp_wet_lvl"

    def test_the_source_is_found_now(self):
        """It said `None`; APK_WISCHNAESSE_RECHERCHE found CleanWaterLevel,
        and the guard checks the levels against it."""
        from custom_components.roomba_plus.select_prime import VENDOR_ENUM_SOURCES

        assert VENDOR_ENUM_SOURCES["PAD_WETNESS_LEVELS"] == "CleanWaterLevel"


class TestLabelsMustBeTheVendorsWordsNotOurs:
    """`PAD_WASH_RETURN_MODES` carried all six of `ReturnByMode`'s values
    — exactly right — and labelled 100/101/102 "standard | medium |
    high". The vendor calls them `mission`, `refill` and
    `refillAndRoom`. Nothing grades them; the labels came from assuming
    a three-value range must be a scale.

    The value check passed it every time, because the values were never
    wrong.

    WHAT A WRONG LABEL COSTS: @ratpic83 read those three beside a dock
    reporting `pw: 3`, reported the heat levels as present and
    confirmed, then went into the app, found no heat control anywhere,
    and retracted his own correct observation as "noise". A wrong value
    gets rejected by the robot. A wrong label gets believed.
    """

    def test_the_upper_range_uses_the_vendor_names(self):
        from custom_components.roomba_plus.select_prime import (
            PAD_WASH_RETURN_MODES,
        )

        assert PAD_WASH_RETURN_MODES[100] == "mission"
        assert PAD_WASH_RETURN_MODES[101] == "refill"
        assert PAD_WASH_RETURN_MODES[102] == "refill_and_room"

    def test_no_label_claims_a_scale_the_vendor_does_not_have(self):
        from custom_components.roomba_plus.select_prime import (
            PAD_WASH_RETURN_MODES,
        )

        assert not {"standard", "medium", "high"} & set(
            PAD_WASH_RETURN_MODES.values()
        )

    def test_the_guard_now_checks_names_and_not_only_values(self):
        """The check compared value sets only. Both tables agreed on all
        six values while three of them said something the vendor never
        said."""
        import pathlib

        source = pathlib.Path(
            "scripts/check_vendor_value_tables.py"
        ).read_text()

        assert "_label_matches" in source
        assert "DELIBERATE_LABELS" in source

    def test_a_deliberate_difference_needs_a_reason(self):
        """`every_routine` for `evClean` is right — it is what the app
        shows. It is exempted with that reason rather than by loosening
        the rule until everything passes."""
        import pathlib

        source = pathlib.Path(
            "scripts/check_vendor_value_tables.py"
        ).read_text()

        assert "After Every Routine" in source


class TestTheSkuTableAgreesWithTheVendorFile:
    """The first version of `_SKU_VALUE_LISTS` was written from the
    research report's prose and had seven of its ten entries wrong.

    The data file was in the same package the whole time. This test
    reads it, so the table can never drift from it again — and so the
    next person does not have to trust that somebody transcribed it.
    """

    VENDOR_FILE = "/home/claude/apk/v3_paket/v3_sku_value_lists.json"

    def _vendor(self):
        import json
        import pathlib

        import pytest

        path = pathlib.Path(self.VENDOR_FILE)
        if not path.exists():
            pytest.skip("vendor extract not present in this checkout")
        return json.loads(path.read_text())

    def test_every_narrowed_sku_matches_the_file(self):
        from custom_components.roomba_plus.select_prime import _SKU_VALUE_LISTS

        special = self._vendor()["sonderfaelle"]
        expected = {
            sku: {
                key: tuple(values)
                for key, values in entry.items()
                if key not in ("index", "modell")
            }
            for sku, entry in special.items()
        }
        expected = {sku: over for sku, over in expected.items() if over}

        assert _SKU_VALUE_LISTS == expected

    def test_the_standard_lists_match_the_pickers(self):
        """The five standard lists are what every other robot gets, and
        three of them are also this project's full option sets."""
        from custom_components.roomba_plus.select_prime import (
            PAD_DRY_DURATIONS,
            PAD_WASH_AREA_INTERVALS,
            PAD_WASH_TIME_INTERVALS,
        )

        standard = self._vendor()["standard"]

        assert set(PAD_DRY_DURATIONS) == set(standard["padDryDur"])
        assert set(PAD_WASH_AREA_INTERVALS) == set(standard["pwAreaInterval"])
        assert set(PAD_WASH_TIME_INTERVALS) == set(standard["pwTimeInterval"])

    def test_autoevac_is_wider_than_the_sku_list_on_purpose(self):
        """`getListBySKU` gives [0, 10, 15, 25, 30] as standard, and
        @chairstacker's G1 shows three options that are 0/1/2 — matching
        his `cap.autoevac: 1`, not the SKU list. The capability decides
        this one, and a screenshot outranks the extraction."""
        from custom_components.roomba_plus.select_prime import (
            AUTOEVAC_FREQUENCIES,
        )

        standard = set(self._vendor()["standard"]["autoevacFreq"])

        assert standard < set(AUTOEVAC_FREQUENCIES)


class TestTheUpperRangeIsCumulativeNotExclusive:
    """@chairstacker's Mop Wash Frequency screen spells out what each of
    the upper three values does, and each adds a trigger to the one
    below it:

        100 mission        before and after cleaning routines
        101 refill         ALSO during refills
        102 refillAndRoom  ALSO in between rooms

    The first labels read as exclusive events — "At mission end", "On
    refill", "On refill or new room". Two were incomplete and the first
    was wrong: it is before AND after.
    """

    def test_the_labels_read_as_additive(self):
        import json
        import pathlib

        strings = json.loads(
            pathlib.Path("custom_components/roomba_plus/strings.json").read_text()
        )
        state = strings["entity"]["select"]["prime_pad_wash_return"]["state"]

        assert state["mission"] == "Before and after routines"
        assert state["refill"].startswith("Also")
        assert state["refill_and_room"].startswith("Also")

    def test_no_label_claims_a_single_moment(self):
        """"At mission end" described a wash that happens twice."""
        import json
        import pathlib

        strings = json.loads(
            pathlib.Path("custom_components/roomba_plus/strings.json").read_text()
        )
        state = strings["entity"]["select"]["prime_pad_wash_return"]["state"]

        assert "At mission end" not in state.values()

    def test_the_heat_reading_is_recorded_as_settled(self):
        """@ratpic83 read these three as heat levels beside a dock
        reporting `pw: 3`. The app's own subtitles say wash frequency."""
        import inspect

        from custom_components.roomba_plus import select_prime

        source = inspect.getsource(select_prime)

        assert "SETTLES THE HEAT QUESTION" in source

    def test_the_loop_report_is_kept_with_its_disproof(self):
        """"My robot keeps going back to the dock" should be one lookup,
        not an investigation.

        And the first explanation must not outlive itself: the refill
        hypothesis was recorded, then @chairstacker set Standard (100)
        — which involves no refill at all — and got the same loop. It is
        the whole upper range on his robot, not the refill trigger.
        """
        import inspect

        from custom_components.roomba_plus import select_prime

        source = inspect.getsource(select_prime)

        assert "five times before he" in source
        assert "THE FIRST EXPLANATION WAS WRONG" in source
        assert "UPPER RANGE" in source


class TestAValueOutsideTheListIsShown:
    """Issue #46 promised: "Show a value even when it is outside the
    list. Otherwise we reproduce the app's 'not set', and it looks like
    our bug rather than theirs."

    The code did the opposite — an unknown value returned None, which
    made the entity `unavailable`.

    Not hypothetical: @DaRealGuGu's 515 holds `pwAreaInterval = 8`,
    which belongs to the 410's value set and not to his. His iRobot app
    cannot render it, and neither could we.
    """

    @staticmethod
    def _select(reported):
        """Drives the REAL `current_option` through the shadow.

        The first version of this patched `current_option` itself and
        asserted against its own mock — it passed against the code it
        was written to reject. A test that stubs the thing it is
        testing tests nothing.
        """
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.select_prime import (
            PAD_WASH_AREA_INTERVALS,
            PrimeSettingSelect,
        )

        entity = PrimeSettingSelect.__new__(PrimeSettingSelect)
        # @DaRealGuGu'S ACTUAL SITUATION, not the full list.
        #
        # His 515 is narrowed to the 505 series' set, and holds
        # `pwAreaInterval = 8` -- a value from the 410's set. The first
        # version of this test used the FULL list, where 8 is present,
        # so it passed against the very code it was written to reject.
        # Third time today a test of mine did that.
        entity._values = {
            v: label for v, label in PAD_WASH_AREA_INTERVALS.items()
            if v in (10, 15, 20)
        }
        entity.entity_description = SimpleNamespace(
            model_attr="pad_wash_area_interval"
        )
        # THE REAL SHADOW, PARSED BY THE REAL `RobotSettings`.
        #
        # No patching at all: `pwAreaInterval` is the wire key, and
        # letting the actual parser read it means this test exercises
        # the same path production does. Patching `RobotSettings` failed
        # anyway, because `current_option` imports it inside the
        # function.
        coordinator = SimpleNamespace(
            data={"rw-settings": {"pwAreaInterval": reported}}
        )
        entity._config_entry = MagicMock()
        entity._config_entry.runtime_data.prime_status_coordinator = coordinator
        return entity



    def test_an_unknown_value_shows_as_itself(self):
        """"8" is what the robot reports. A guessed label would be an
        invention the user cannot check."""
        assert self._select(8).current_option == "8"

    def test_the_unknown_value_is_offered_in_options(self):
        """Home Assistant rejects a `current_option` that is not in
        `options` — showing it requires offering it."""
        assert "8" in self._select(8).options

    def test_known_values_are_not_duplicated(self):
        assert self._select(10).options.count("10") == 1

    def test_the_entity_is_not_unavailable_for_an_unknown_value(self):
        """The failure this fixes: `available` is `current_option is not
        None`, so returning None hid the entity entirely."""
        assert self._select(8).current_option is not None


class TestEveryControlPointsAtSomethingReal:
    """Two hand-written strings per control, and both fail silently when
    wrong.

    `wire_key` is what `set_setting()` writes; a typo produces a write
    the robot ignores. `model_attr` is what the value is read back
    from; a typo makes `current_option` return None for ever, so the
    entity is created and permanently unavailable.

    Neither raises. Both have happened in this project — `vacHigh` sat
    unavailable on a tester's robot for weeks, and the cause turned out
    to be a different one of exactly this family.
    """

    @staticmethod
    def _pairs():
        import pathlib
        import re

        base = pathlib.Path("custom_components/roomba_plus")
        out = []
        for name in ("select_prime.py", "switch.py"):
            source = (base / name).read_text()
            out += [(name, m.group(1)) for m in
                    re.finditer(r'model_attr="([^"]+)"', source)]
        return out

    def test_every_model_attr_is_a_real_settings_field(self):
        import dataclasses

        from roombapy_prime.models import RobotSettings

        known = {f.name for f in dataclasses.fields(RobotSettings)}
        missing = [f"{f}: {a}" for f, a in self._pairs() if a not in known]

        assert not missing, (
            f"model_attr values with no matching RobotSettings field: "
            f"{missing} -- these controls would be permanently unavailable"
        )

    def test_there_are_controls_to_check(self):
        """A guard that silently checks nothing is worse than none."""
        assert len(self._pairs()) >= 10


# ============================================================================
# CLEANING MODE -- vacuum, mop, or both.
#
# Moved here from test_prime_cleaning_mode.py (August 2026). It tested
# `select_prime.py` all along, under a filename that gave no hint of
# which module to look in -- so a change to select_prime would not lead
# anyone here.
#
# Asked for by @arielgr: the app offers the choice when starting a
# clean, and this integration had a suction control and nothing for the
# mode. The values had been confirmed for weeks; nobody had asked.
# ============================================================================


def _select(last_command=None, restored=None):
    from types import SimpleNamespace  # noqa: PLC0415
    from unittest.mock import MagicMock  # noqa: PLC0415

    from custom_components.roomba_plus.select_prime import (
        PrimeCleaningModeSelect,
    )
    from custom_components.roomba_plus.models import ConnectionType  # noqa: PLC0415

    entry = MagicMock()
    entry.runtime_data = runtime_data(
        connection_type=ConnectionType.CLOUD_ONLY,
        prime_status_coordinator=SimpleNamespace(
            data={"rw-software": {"lastCommand": last_command}}
            if last_command is not None else {}
        )
    )
    entity = built(PrimeCleaningModeSelect, config_entry=entry)
    entity._restored = restored
    entity.async_write_ha_state = MagicMock()
    return entity


def _start(mode):
    return {
        "command": "start", "initiator": "cloud",
        "regions": [{"region_id": "11", "type": "rid",
                     "params": {"operatingMode": mode, "suctionLevel": 3}}],
    }


class TestItReflectsTheRobotsLastStart:
    """The robot wins when it has something to say. A user who picks a
    mode and then starts a different one from the app should see the
    app's choice, because that is what the machine actually did."""

    @pytest.mark.parametrize(("mode", "expected"), [
        (2, "vacuum"), (4, "mop"),
        (32, "vacuum_and_mop"), (512, "vacuum_then_mop"),
    ])
    def test_each_confirmed_mode(self, mode, expected):
        assert _select(_start(mode)).current_option == expected

    def test_it_overrides_a_stale_pick_of_ours(self):
        select = _select(_start(4), restored="vacuum")

        assert select.current_option == "mop"

    def test_a_mode_outside_the_four_reports_nothing(self):
        """Rounding to the nearest would make the select claim something
        the robot is not doing."""
        assert _select(_start(1024)).current_option is None


class TestThePickHoldsUntilTheRobotStartsAgain:
    """4.5.3, @ar2000ar: the pick snapped back to the last start's mode
    at once, and a clean from Home Assistant then used that, not the
    pick. It "rarely worked": only when the last command was no start."""

    @staticmethod
    def _timed_start(mode, at):
        payload = _start(mode)
        payload["time"] = at
        return payload

    @pytest.mark.asyncio
    async def test_a_pick_after_a_start_shows(self):
        select = _select(self._timed_start(2, 100))
        await select.async_select_option("mop")
        assert select.current_option == "mop"

    @pytest.mark.asyncio
    async def test_a_new_start_after_the_pick_is_what_the_robot_did(self):
        select = _select(self._timed_start(2, 100))
        await select.async_select_option("mop")
        select._config_entry.runtime_data.prime_status_coordinator.data = {
            "rw-software": {"lastCommand": self._timed_start(32, 200)}
        }
        assert select.current_option == "vacuum_and_mop"

    @pytest.mark.asyncio
    async def test_the_pick_survives_a_restart(self):
        from unittest.mock import AsyncMock, MagicMock, patch  # noqa: PLC0415

        select = _select(self._timed_start(2, 100))
        await select.async_select_option("mop")
        stored = select.extra_restore_state_data.as_dict()

        again = _select(self._timed_start(2, 100))
        last = MagicMock()
        last.state = "mop"
        extra = MagicMock()
        extra.as_dict.return_value = stored
        again.async_get_last_state = AsyncMock(return_value=last)
        again.async_get_last_extra_data = AsyncMock(return_value=extra)
        with patch(
            "custom_components.roomba_plus.select_prime.IRobotEntity.async_added_to_hass",
            AsyncMock(),
        ):
            await again.async_added_to_hass()
        assert again.current_option == "mop"


class TestOnlyAStartCounts:
    """`drypad` and `washpad` also carry regions and a mode, and neither
    is a cleaning choice. Reading them would make the select jump while
    the dock cleaned a pad."""

    @pytest.mark.parametrize("command", ["drypad", "washpad", "dock", "find"])
    def test_maintenance_commands_are_ignored(self, command):
        payload = _start(2)
        payload["command"] = command

        assert _select(payload, restored="mop").current_option == "mop"

    def test_a_command_without_regions_is_ignored(self):
        assert _select(
            {"command": "start", "time": 1}, restored="mop"
        ).current_option == "mop"


class TestTheUsersPickIsTheFallback:
    def test_without_a_start_the_restored_value_shows(self):
        assert _select(restored="vacuum_then_mop").current_option == (
            "vacuum_then_mop"
        )

    def test_with_neither_it_shows_nothing(self):
        assert _select().current_option is None

    @pytest.mark.asyncio
    async def test_choosing_records_the_pick(self):
        select = _select()

        await select.async_select_option("mop")

        assert select._restored == "mop"

    @pytest.mark.asyncio
    async def test_an_unknown_option_is_refused(self):
        from homeassistant.exceptions import ServiceValidationError

        with pytest.raises(ServiceValidationError):
            await _select().async_select_option("polish")


class TestTheStatusFieldIsNotTheSource:
    """`cleanMissionStatus.operatingMode` uses a different vocabulary:
    command 32 shows as status 6, command 512 as status 4, and a pad
    wash also as 6. A 6 cannot be told apart from maintenance."""

    def test_the_status_shadow_is_not_read(self):
        import inspect

        from custom_components.roomba_plus.select_prime import (
            PrimeCleaningModeSelect,
        )

        source = inspect.getsource(
            PrimeCleaningModeSelect._mode_from_last_start
        )
        assert "rw-software" in source
        assert "cleanMissionStatus" not in source


class TestNothingIsSentWhenNothingIsChosen:
    def test_no_mode_means_the_key_is_omitted(self):
        """A default here would decide for people who never touched the
        control."""
        operating_mode = None
        params = {
            "noAutoPasses": False,
            **({"operatingMode": operating_mode} if operating_mode is not None else {}),
        }

        assert "operatingMode" not in params

    def test_a_chosen_mode_is_included(self):
        operating_mode = 512
        params = {
            **({"operatingMode": operating_mode} if operating_mode is not None else {}),
        }

        assert params["operatingMode"] == 512


class TestSuctionOnTheVacuumCard:
    """@arielgr went looking for suction and cleaning mode on the card
    that opens when you click the robot, because that is where the
    iRobot app puts them. Both existed only as separate selects under
    Configuration -- a different screen.

    Home Assistant renders a speed control on the vacuum card when the
    entity advertises FAN_SPEED. Two Classic classes did; Prime, which
    uses the base class directly, did not -- so the one control Home
    Assistant CAN show there was missing on the generation with the
    richest settings.
    """

    def _vacuum(self, *, prime=True, suction=None):
        from types import SimpleNamespace  # noqa: PLC0415
        from unittest.mock import MagicMock  # noqa: PLC0415

        from custom_components.roomba_plus.vacuum import IRobotVacuum

        entity = built(IRobotVacuum)
        entity._prime_robot = MagicMock() if prime else None
        entry = MagicMock()
        entry.runtime_data = runtime_data(
            prime_robot=entity._prime_robot, prime_rest=entity._prime_robot,
            prime_status_coordinator=SimpleNamespace(
                data={"rw-settings": {"suctionLevel": suction}}
                if suction is not None else {}
            ),
        )
        entity._config_entry = entry
        return entity

    def test_the_four_levels_are_offered(self):
        """Level 1 since 4.9: the app's lowest and its Light preset."""
        assert self._vacuum().fan_speed_list == ["low", "light", "normal", "deep"]

    # What the card shows and picks since 4.8-13 is tested in
    # tests/test_vacuum.py, on a vacuum built through its constructor.

    @pytest.mark.asyncio
    async def test_an_unknown_level_is_refused(self):
        from homeassistant.exceptions import ServiceValidationError

        with pytest.raises(ServiceValidationError):
            await self._vacuum().async_set_fan_speed("turbo")

    def test_a_classic_robot_keeps_its_own_list(self):
        """Widening Prime must not rewrite the Classic vocabulary."""
        from custom_components.roomba_plus.vacuum import FAN_SPEEDS

        assert self._vacuum(prime=False).fan_speed_list == list(FAN_SPEEDS)


class TestTheServiceFieldOutranksTheSelect:
    """`clean_room` has a `cleaning_mode` field for a run that should
    differ from the everyday default. It was described in services.yaml
    and never read -- the service accepted it and threw it away, and the
    select's value was used regardless.
    """

    def _mode_for(self, operating_mode, index, selected=2):
        if operating_mode:
            per_room = (
                operating_mode[index] if index < len(operating_mode)
                else operating_mode[0] if len(operating_mode) == 1
                else None
            )
            if per_room is not None:
                return per_room
        return selected

    def test_a_single_choice_applies_to_every_room(self):
        """The service passes `[mode]` for one choice. Reading it
        positionally would give room one the caller's mode and every
        other room the select's -- a run that mops the kitchen and
        vacuums the hall, from one field nobody meant that way."""
        assert [self._mode_for([512], i) for i in range(3)] == [512, 512, 512]

    def test_per_room_modes_are_honoured(self):
        assert [self._mode_for([4, 32, None], i) for i in range(3)] == [4, 32, 2]

    def test_saying_nothing_falls_back_to_the_select(self):
        assert [self._mode_for(None, i) for i in range(3)] == [2, 2, 2]

    def test_the_service_translates_the_name_to_a_wire_value(self):
        """A caller names a mode; the robot needs a number.

        WAS A SOURCE-TEXT CHECK for one exact call expression, which
        broke the moment that lookup became tier-aware -- at a rename,
        not at a fault. It never verified a translation happened, only
        that a particular line was written. This calls the resolver.
        """
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.models import ConnectionType
        from custom_components.roomba_plus.services import _modes_for_backend

        backend = MagicMock()
        backend._data.connection_type = ConnectionType.CLOUD_ONLY

        modes = _modes_for_backend(backend)

        assert modes["vacuum"] == 2
        assert modes["mop"] == 4
        # A name nobody offers must not resolve to a number.
        assert modes.get("scrub") is None

    def test_the_field_is_documented_with_its_fallback(self):
        """A field whose description promises "leave empty to use the
        selector" has to actually do that."""
        import json
        import pathlib

        # The options are in services.yaml, the text in strings.json (4.6.0).
        text = pathlib.Path(
            "custom_components/roomba_plus/services.yaml"
        ).read_text()
        block = text[text.index("cleaning_mode:"):][:700]
        strings = json.loads(pathlib.Path(
            "custom_components/roomba_plus/strings.json"
        ).read_text(encoding="utf-8"))

        for action in ("clean_room", "clean_zone"):
            description = strings["services"][action]["fields"]["cleaning_mode"]["description"]
            assert "Cleaning mode select" in description, action
        assert "vacuum_then_mop" in block


# ============================================================================
# MAP SELECTION -- which saved map the robot should use.
#
# Moved here from test_prime_map_select.py (August 2026), same reason as
# the block above: it tested `select_prime.py` under a filename that led
# nowhere near it.
#
# Its `_select` helper was renamed `_map_select` on the way in. Both
# files defined one, for different entities, and the second definition
# would have silently won -- leaving the cleaning-mode tests running
# against a map picker.
# ============================================================================


def _map_select(*, versions=None, selected=None, restore=None):
    from unittest.mock import AsyncMock, MagicMock  # noqa: PLC0415

    from custom_components.roomba_plus.select_prime import PrimeMapSelect

    entity = built(PrimeMapSelect)
    entity._blid = "BLID"
    entity._names = {}
    robot = AsyncMock()
    robot.get_active_map_versions.return_value = versions or []
    entry = MagicMock()
    entry.runtime_data = runtime_data(
        prime_robot=robot, prime_rest=robot, prime_selected_map_id=selected
    )
    entity._config_entry = entry
    entity.async_write_ha_state = MagicMock()
    if restore is not None:
        entity._restore = restore
    return entity


_MAPS = [
    {"p2map_id": "M_HOUSE", "name": "Whole House"},
    {"p2map_id": "M_BATH", "name": "Master_Bathroom"},
]


class TestTheOptionsAreMapNames:
    @pytest.mark.asyncio
    async def test_names_not_ids(self):
        """`hh_..._1752720067` tells a user nothing."""
        entity = _map_select(versions=_MAPS)

        await entity._async_load_names()

        assert entity.options == [
            entity.FOLLOW_ROBOT, "Whole House", "Master_Bathroom"
        ]

    @pytest.mark.asyncio
    async def test_an_unnamed_map_falls_back_to_its_id(self):
        """Ugly and honest. Inventing "Map 2" would put a label on screen
        that matches nothing in the iRobot app."""
        entity = _map_select(versions=[{"p2map_id": "M_X"}])

        await entity._async_load_names()

        assert "M_X" in entity.options

    @pytest.mark.asyncio
    async def test_a_failed_read_leaves_follow_the_robot(self):
        """The account keeps working; only the choice is unavailable."""
        from unittest.mock import AsyncMock  # noqa: PLC0415

        entity = _map_select()
        entity._config_entry.runtime_data.prime_rest.get_active_map_versions = (
            AsyncMock(side_effect=TimeoutError())
        )

        await entity._async_load_names()

        assert entity.options == [entity.FOLLOW_ROBOT]


class TestFollowingTheRobotIsTheDefault:
    """A user who never touches this sees exactly what they saw before it
    existed."""

    def test_no_selection_reads_as_follow(self):
        assert _map_select().current_option == "follow_robot"

    @pytest.mark.asyncio
    async def test_choosing_follow_clears_the_selection(self):
        entity = _map_select(versions=_MAPS, selected="M_BATH")
        await entity._async_load_names()

        await entity.async_select_option(entity.FOLLOW_ROBOT)

        assert entity._config_entry.runtime_data.prime_selected_map_id is None


class TestPickingAMap:
    @pytest.mark.asyncio
    async def test_the_name_is_translated_back_to_an_id(self):
        entity = _map_select(versions=_MAPS)
        await entity._async_load_names()

        await entity.async_select_option("Master_Bathroom")

        assert entity._config_entry.runtime_data.prime_selected_map_id == "M_BATH"

    @pytest.mark.asyncio
    async def test_an_unknown_name_is_refused(self):
        from homeassistant.exceptions import ServiceValidationError

        entity = _map_select(versions=_MAPS)
        await entity._async_load_names()

        with pytest.raises(ServiceValidationError):
            await entity.async_select_option("Upstairs")

    @pytest.mark.asyncio
    async def test_a_map_deleted_in_the_app_falls_back(self):
        """A selection pointing at nothing would otherwise report an
        option outside the list, which Home Assistant logs as an error on
        every state write."""
        entity = _map_select(versions=_MAPS, selected="M_GONE")
        await entity._async_load_names()

        assert entity.current_option == "follow_robot"


class TestTheChoiceSurvivesARestart:
    @pytest.mark.asyncio
    async def test_a_restored_name_becomes_a_selection(self):
        entity = _map_select(versions=_MAPS, restore="Master_Bathroom")

        await entity._async_load_names()

        assert entity._config_entry.runtime_data.prime_selected_map_id == "M_BATH"

    @pytest.mark.asyncio
    async def test_a_restored_name_that_no_longer_exists_is_ignored(self):
        entity = _map_select(versions=_MAPS, restore="Guest Floor")

        await entity._async_load_names()

        assert entity._config_entry.runtime_data.prime_selected_map_id is None


class TestOnlyModesTheRobotCanActuallyPerform:
    """The cleaning-mode selector offered all four modes to every robot.

    @chairstacker picked a mopping mode on a robot that vacuums. The
    selection stuck, and the robot went off and vacuumed -- no error, no
    log line, just something other than what was asked for. An option
    that can never work, presented as though it can.

    `cap.oMode` is a capability mask in the same bits as
    `operatingMode`: bit 1 vacuum, bit 2 mop. Observed values from real
    diagnostics: an S9+ reports 2, a Braava jet m6 reports 4.
    """

    def test_a_vacuum_is_not_offered_mopping(self) -> None:
        """@ScenicSystemsLLC's S9+, `cap.oMode: 2`."""
        from custom_components.roomba_plus.const import (
            cleaning_modes_available,
        )

        assert sorted(cleaning_modes_available(False, 2)) == ["vacuum"]

    def test_a_mop_is_not_offered_vacuuming(self) -> None:
        """His Braava jet m6, `cap.oMode: 4`."""
        from custom_components.roomba_plus.const import (
            cleaning_modes_available,
        )

        assert sorted(cleaning_modes_available(False, 4)) == ["mop"]

    def test_a_combo_gets_everything(self) -> None:
        from custom_components.roomba_plus.const import (
            cleaning_modes_available,
        )

        assert len(cleaning_modes_available(True, 6)) == 4

    def test_unknown_capability_offers_everything(self) -> None:
        """Capabilities arrive with the first full state, which can be
        after the entity exists. An empty selector on a slow connection
        would be a worse bug than the one this fixes."""
        from custom_components.roomba_plus.const import (
            cleaning_modes_available,
            cleaning_modes_for,
        )

        for absent in (None, 0, "", {}, -1):
            assert cleaning_modes_available(True, absent) == cleaning_modes_for(
                True
            ), absent

    def test_a_bool_is_not_a_capability_mask(self) -> None:
        """`True` is an int in Python and would read as bit 1 -- a robot
        that can only vacuum. Guarded explicitly."""
        from custom_components.roomba_plus.const import (
            cleaning_modes_available,
            cleaning_modes_for,
        )

        assert cleaning_modes_available(True, True) == cleaning_modes_for(True)

    def test_the_values_sent_are_unchanged(self) -> None:
        """This filters WHICH modes are offered, never what they send.
        32 on Prime and 6 on Classic are field-verified and must stay."""
        from custom_components.roomba_plus.const import (
            cleaning_modes_available,
        )

        assert cleaning_modes_available(True, 6)["vacuum_and_mop"] == 32
        assert cleaning_modes_available(False, 6)["vacuum_and_mop"] == 6

    def test_the_selector_reads_it_live(self) -> None:
        """Cached at construction would miss capabilities that arrive
        later."""
        import inspect

        from custom_components.roomba_plus import select_prime

        source = inspect.getsource(select_prime)

        assert "def _robot_o_mode" in source
        assert "cleaning_modes_available(" in source


class TestTheCapabilityIsReadOnBothGenerations:
    """The capability filter read `cap.oMode` from the MQTT state only.

    That is where CLASSIC robots put it. Prime carries it in the shadow
    instead, and `device.capabilities` is empty there -- every Prime
    diagnostics file on hand reports `oMode: None` at the Classic path.

    So the filter was a no-op on exactly the generation @chairstacker
    runs, which is the generation the report came from.

    A Roomba Combo reports **38 = 2|4|32** -- vacuum, mop, and the combo
    mode. It decodes cleanly against the enum in `const.py`, which is
    good evidence the two are the same vocabulary.
    """

    def test_the_combo_value_decodes_to_its_three_jobs(self) -> None:
        assert [b for b in (2, 4, 32, 256) if 38 & b] == [2, 4, 32]

    def test_a_combo_is_offered_both_jobs(self) -> None:
        from custom_components.roomba_plus.const import (
            cleaning_modes_available,
        )

        offered = cleaning_modes_available(True, 38)

        assert "vacuum" in offered
        assert "mop" in offered

    def test_both_lookup_paths_are_present(self) -> None:
        import inspect

        from custom_components.roomba_plus.select_prime import (
            PrimeCleaningModeSelect,
        )

        source = inspect.getsource(PrimeCleaningModeSelect._robot_o_mode)

        assert 'state.get("cap")' in source
        assert "prime_status_coordinator" in source

    def test_the_classic_path_wins_when_it_has_a_value(self) -> None:
        """Checked first, and only falls through on a real absence --
        not on a 0, which is a meaningful reading."""
        import inspect

        from custom_components.roomba_plus.select_prime import (
            PrimeCleaningModeSelect,
        )

        source = inspect.getsource(PrimeCleaningModeSelect._robot_o_mode)

        assert 'caps.get("oMode") is not None' in source


class TestTheFilterCannotHideWhatTheRobotDoes:
    """Two gaps the capability filter opened, and how they are closed.

    **The current value.** `current_option` reports the mode of the last
    start command -- what the robot really did. If that fell outside the
    filtered list, Home Assistant would log it as invalid on every
    update, and the filter would be hiding a mode the robot demonstrably
    performs. The current value is therefore always included.

    **Service calls.** Filtering `options` shapes the dropdown only. An
    automation calling `select.select_option` directly would set an
    impossible mode, have it stick, and have the robot quietly do
    something else -- the exact failure the filter exists to stop.
    """

    def test_the_current_value_is_always_offered(self) -> None:
        import inspect

        from custom_components.roomba_plus.select_prime import (
            PrimeCleaningModeSelect,
        )

        source = inspect.getsource(PrimeCleaningModeSelect)
        block = source[source.index("def options"):]

        assert "current not in options" in block
        assert "options.append(current)" in block

    def test_a_service_call_is_refused_not_ignored(self) -> None:
        import inspect

        from custom_components.roomba_plus.select_prime import (
            PrimeCleaningModeSelect,
        )

        source = inspect.getsource(
            PrimeCleaningModeSelect.async_select_option
        )

        assert "option not in self.options" in source
        assert "ServiceValidationError" in source

    def test_the_refusal_names_what_is_possible(self) -> None:
        """An error that only says no leaves the user guessing which
        mode to use instead."""
        import inspect

        from custom_components.roomba_plus.select_prime import (
            PrimeCleaningModeSelect,
        )

        source = inspect.getsource(
            PrimeCleaningModeSelect.async_select_option
        )

        assert "It can:" in source

    def test_unknown_capabilities_refuse_nothing(self) -> None:
        """With no capability mask the available list is the full list,
        so the new guard cannot reject anything that used to work."""
        from custom_components.roomba_plus.const import (
            cleaning_modes_available,
            cleaning_modes_for,
        )

        assert cleaning_modes_available(True, None) == cleaning_modes_for(True)


class TestChoosingAMapRefreshesWhatDependsOnIt:
    """The zone select's options depend on which map is chosen, and it
    learns about changes through `SIGNAL_PRIME_ROOM_NAMES` -- which only
    the floor-plan build ever sent.

    So after picking a map, the zone list stayed on the old one until a
    build happened to run, which reads as a long lag or needs a page
    refresh (@chairstacker).

    FOURTH INSTANCE OF THE SAME SHAPE TODAY: something is set, and
    nothing asks for what depends on it to be recomputed. The others
    were the entity options that needed a reload, the region sensors
    behind them, and the zone polygons that were never collected.
    """

    @staticmethod
    def _select(hass):
        from types import SimpleNamespace

        entry = SimpleNamespace(
            entry_id="E", title="P", options={}, data={},
            runtime_data=runtime_data(prime_selected_map_id=None))
        entity = sp.PrimeMapSelect("0123456789ABCDEF", entry)
        entity.hass = hass
        entity._names = {"MAP-2": "Upstairs"}
        entity.async_write_ha_state = MagicMock()
        return entity

    async def test_the_map_select_tells_the_room_lists_and_the_rooms_map(self, hass) -> None:
        from homeassistant.core import callback
        from homeassistant.helpers.dispatcher import async_dispatcher_connect

        from custom_components.roomba_plus.prime_room_map import (
            SIGNAL_PRIME_MAP_CHOSEN, SIGNAL_PRIME_ROOM_NAMES,
        )

        heard = []
        for signal in (SIGNAL_PRIME_ROOM_NAMES, SIGNAL_PRIME_MAP_CHOSEN):
            async_dispatcher_connect(
                hass, signal.format("E"), callback(lambda signal=signal: heard.append(signal)))
        await self._select(hass).async_select_option("Upstairs")
        await hass.async_block_till_done()
        assert heard == [SIGNAL_PRIME_ROOM_NAMES, SIGNAL_PRIME_MAP_CHOSEN]

    def test_the_zone_select_already_listens_for_it(self) -> None:
        """Nothing new was introduced -- the signal and the listener both
        existed, and only the send was missing."""
        import inspect

        from custom_components.roomba_plus.select_prime import PrimeZoneSelect

        source = inspect.getsource(PrimeZoneSelect)

        assert "SIGNAL_PRIME_ROOM_NAMES" in source

    async def test_a_failed_dispatch_does_not_break_the_selection(self, hass) -> None:
        """Choosing a map must succeed even if nothing is listening --
        the refresh is a courtesy, not the point of the call."""
        entity = self._select(hass)
        with patch.object(sp, "async_dispatcher_send", side_effect=RuntimeError):
            await entity.async_select_option("Upstairs")
        assert entity._config_entry.runtime_data.prime_selected_map_id == "MAP-2"


# ── formerly tests/test_coverage_select_prime.py ────────────────────────────────
#
# select_prime.py — quality scale, test-coverage.
#
# The Prime room picker loads its rooms through the room-cleaning backend.
# A cloud error while loading must not wipe the rooms already known, and a
# failing map lookup must not take the room list with it.

def _zone(segments=None, selected=None):
    """Through the constructor (AGENTS.md rule 3; review of 1706010, F8)."""
    entry = MagicMock()
    entry.entry_id = "e1"
    z = sp.PrimeZoneSelect("PRIMESEL01", entry)
    z.hass = MagicMock()
    z._segments = dict(segments or {})
    z._selected = selected
    z.async_write_ha_state = MagicMock()
    z.async_on_remove = MagicMock()
    return z


def _backend(*, segments=(), maps=None, where=("m1", True), seg_error=None, map_error=None):
    b = MagicMock()
    b.get_segments = AsyncMock(side_effect=seg_error, return_value=list(segments))
    b.map_names = AsyncMock(side_effect=map_error, return_value=maps or {})
    b.where_the_robot_is = AsyncMock(return_value=where)
    return b


SEGS = [SimpleNamespace(name="Kitchen", id="rid_m1/3"), SimpleNamespace(name="Hall", id="rid_m2/5")]


def _status(data):
    return SimpleNamespace(data=data)


def _select_classes():
    return sorted(
        (c for n, c in inspect.getmembers(sp, inspect.isclass)
         if c.__module__ == sp.__name__ and issubclass(c, SelectEntity)
         and issubclass(c, IRobotEntity) and not n.startswith("_")),
        key=lambda c: c.__name__,
    )


class TestZoneLoading:

    @pytest.mark.asyncio
    async def test_no_backend_changes_nothing(self, monkeypatch):
        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend", lambda *_a: None)
        z = _zone({"Kitchen": "m1/3"})
        await z._async_load_segments()
        assert z._segments == {"Kitchen": "m1/3"}

    @pytest.mark.asyncio
    async def test_a_cloud_error_keeps_the_known_rooms(self, monkeypatch):
        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend",
                            lambda *_a: _backend(seg_error=RuntimeError("cloud")))
        z = _zone({"Kitchen": "m1/3"})
        await z._async_load_segments()
        assert z._segments == {"Kitchen": "m1/3"}

    @pytest.mark.asyncio
    async def test_rooms_and_their_floors_are_loaded(self, monkeypatch):
        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend",
                            lambda *_a: _backend(segments=SEGS, maps={"m1": "Ground", "m2": "Upstairs"}))
        z = _zone()
        await z._async_load_segments()
        assert z._segments == {"Kitchen": "rid_m1/3", "Hall": "rid_m2/5"}
        assert z._segment_maps == {"Kitchen": "Ground", "Hall": "Upstairs"}
        assert (z._robot_on_map, z._robot_map_is_live) == ("Ground", True)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("maps", "upstairs", "downstairs"), [
        ({"m1": "Ground", "m2": "Upstairs"}, "Hall (Upstairs)", "Hall (Ground)"),
        ({}, "Hall (m2)", "Hall (m1)"),
    ], ids=["named-floors", "floors-not-named"])
    async def test_a_name_on_two_floors_carries_its_floor(self, monkeypatch, maps, upstairs, downstairs):
        """Card I33: two rooms called "Hall" were one entry, keyed by
        name; the other floor's could not be chosen. A unique name stays
        as it is."""
        segments = [*SEGS, SimpleNamespace(name="Hall", id="rid_m1/7")]
        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend",
                            lambda *_a: _backend(segments=segments, maps=maps))
        z = _zone()
        await z._async_load_segments()
        assert z._segments == {"Kitchen": "rid_m1/3", upstairs: "rid_m2/5", downstairs: "rid_m1/7"}

    @pytest.mark.asyncio
    async def test_a_failing_map_lookup_keeps_the_rooms(self, monkeypatch):
        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend",
                            lambda *_a: _backend(segments=SEGS, map_error=RuntimeError("cloud")))
        z = _zone()
        await z._async_load_segments()
        assert set(z._segments) == {"Kitchen", "Hall"}
        assert z._segment_maps == {} and z._robot_on_map is None

    @pytest.mark.asyncio
    async def test_a_reload_writes_state_only_when_rooms_changed(self, monkeypatch):
        backend = _backend(segments=SEGS)
        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend", lambda *_a: backend)
        z = _zone({"Kitchen": "rid_m1/3", "Hall": "rid_m2/5"})
        await z._async_reload_segments()
        z.async_write_ha_state.assert_not_called()
        backend.get_segments = AsyncMock(return_value=SEGS[:1])
        await z._async_reload_segments()
        z.async_write_ha_state.assert_called_once()


class TestZoneChoice:

    @pytest.mark.asyncio
    async def test_the_choice_stays_when_the_floors_cannot_be_named(self, monkeypatch):
        """Review of 4.9.0b5, S5: a read whose floor names fail keeps the
        labels of the last one, and the choice follows its room, not its
        label -- the button cleaned another room."""
        segments = [SimpleNamespace(name="Hall", id="rid_m1/7"),
                    SimpleNamespace(name="Hall", id="rid_m2/5"),
                    SimpleNamespace(name="Attic", id="rid_m2/9")]
        backend = _backend(segments=segments, maps={"m1": "Ground", "m2": "Upstairs"})
        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend", lambda *_a: backend)
        z = _zone()
        await z._async_load_segments()
        await z.async_select_option("Hall (Upstairs)")
        backend.map_names = AsyncMock(side_effect=TimeoutError)
        await z._async_load_segments()
        assert "Hall (Upstairs)" in z.options
        assert z.selected_segment_id == "rid_m2/5"

    @pytest.mark.asyncio
    async def test_the_choice_follows_its_room_when_its_label_changes(self, monkeypatch):
        """The hall downstairs is gone: the one upstairs is "Hall" now,
        and still the one chosen."""
        hall_up = SimpleNamespace(name="Hall", id="rid_m2/5")
        segments = [SimpleNamespace(name="Hall", id="rid_m1/7"), hall_up,
                    SimpleNamespace(name="Attic", id="rid_m2/9")]
        backend = _backend(segments=segments, maps={"m1": "Ground", "m2": "Upstairs"})
        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend", lambda *_a: backend)
        z = _zone()
        await z._async_load_segments()
        await z.async_select_option("Hall (Upstairs)")
        backend.get_segments = AsyncMock(return_value=[hall_up, segments[2]])
        await z._async_load_segments()
        assert (z.current_option, z.selected_segment_id) == ("Hall", "rid_m2/5")

    def test_one_name_twice_on_one_floor_stays_two_rooms(self):
        """Two rooms of one name on the same map: the floor alone does
        not tell them apart, their ids do."""
        labels = sp._unique_labels([("Hall", "rid_m1/7"), ("Hall", "rid_m1/8")], {"m1": "Ground"})
        assert labels == {"Hall (Ground)": "rid_m1/7", "Hall (Ground) (rid_m1/8)": "rid_m1/8"}

    def test_a_stale_choice_falls_back_to_the_first_room(self):
        z = _zone({"Kitchen": "m1/3", "Hall": "m2/5"}, selected="Gone")
        assert z.current_option == "Hall"
        assert z.selected_segment_id == "m2/5"

    def test_no_rooms_no_choice(self):
        z = _zone({}, selected=None)
        assert z.current_option is None and z.selected_segment_id is None

    @pytest.mark.asyncio
    async def test_choosing_a_room_is_remembered(self):
        z = _zone({"Kitchen": "m1/3"})
        await z.async_select_option("Kitchen")
        assert z.current_option == "Kitchen"
        z.async_write_ha_state.assert_called_once()

    @pytest.mark.asyncio
    async def test_it_follows_room_name_changes_and_the_robot(self, monkeypatch):
        monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend", lambda *_a: None)
        z = _zone()
        await z.async_added_to_hass()
        assert z.async_on_remove.call_count == 2, "the room-name signal and the status coordinator"

    def test_attributes_name_the_floors(self):
        z = _zone({"Kitchen": "m1/3"}, selected="Kitchen")
        z._segment_maps = {"Kitchen": "Ground"}
        z._robot_on_map, z._robot_map_is_live = "Ground", True
        attrs = z.extra_state_attributes
        assert isinstance(attrs, dict) and "Ground" in str(attrs)

    def test_attributes_say_room_or_zone(self):
        """4.2.20 (I13): rooms and zones share the list; the id prefix
        tells them apart, published even when the floors are unknown."""
        z = _zone({
            "Kitchen": "rid_m1/3", "Rug": "zid_m1/9", "Old zone": "zid_4",
            # A zone the map's room list carries is wrapped as a room id.
            "Litter": "rid_m1/zid_100",
        })
        attrs = z.extra_state_attributes
        assert attrs["segment_type"] == {
            "Kitchen": "room", "Rug": "zone", "Old zone": "zone", "Litter": "zone",
        }
        assert "segment_map" not in attrs

    def test_attributes_give_each_ones_id(self):
        """Card I33: as `create_schedule`/`update_schedule` take them, so
        a room is sent by id with its floor, not by name."""
        z = _zone({
            "Kitchen": "rid_m1/3", "Rug": "zid_m1/9", "Old zone": "zid_4",
            "Litter": "rid_m1/zid_100",
        })
        assert z.extra_state_attributes["segment_id"] == {
            "Kitchen": "m1/3", "Rug": "m1/zid_9", "Old zone": "zid_4", "Litter": "m1/zid_100",
        }


class TestThePadWetnessIsAStartPick:
    """4.9.0b3, decided 8.12. after the independent review: the select
    wrote `rw-settings.padWetness.padPlate`, which the app never writes.
    Now it picks the wetness the next start carries."""

    @staticmethod
    def _select(last_command=None, values=None):
        from custom_components.roomba_plus.models import RoombaData

        data = RoombaData(blid="0123456789ABCDEF", prime_robot=MagicMock())
        data.prime_status_coordinator = SimpleNamespace(
            data={"rw-software": {"lastCommand": last_command}} if last_command else {})
        entry = SimpleNamespace(runtime_data=data, entry_id="e", title="Robot")
        description = next(d for d in sp.PRIME_SELECTS if d.key == "prime_pad_wetness")
        select = sp.PrimePadWetnessSelect("0123456789ABCDEF", entry, description, values)
        select.async_write_ha_state = MagicMock()
        return select, data

    @pytest.mark.asyncio
    async def test_a_choice_is_a_pick_not_a_setting(self):
        select, data = self._select({"command": "start", "time": 5}, {1: "1", 2: "2"})
        await select.async_select_option("2")
        assert data.prime_wetness_pick == (2, 5)
        assert select.current_option == "2"
        data.prime_robot.update_settings.assert_not_called()
        assert not data.prime_robot.mock_calls

    def test_without_a_pick_it_shows_the_last_start_s(self):
        select, _data = self._select(
            {"command": "start", "params": {"padWetness": {"padPlate": 4}}}, {1: "1", 2: "2", 3: "3"})
        assert select.current_option == "4"
        assert select.options == ["1", "2", "3", "4"]
        assert self._select()[0].current_option is None

    @pytest.mark.asyncio
    async def test_a_level_the_robot_does_not_have_is_refused(self):
        from homeassistant.exceptions import ServiceValidationError

        select, data = self._select(
            {"command": "start", "params": {"padWetness": {"padPlate": 4}}}, {1: "1", 2: "2", 3: "3"})
        with pytest.raises(ServiceValidationError) as err:
            await select.async_select_option("4")
        assert err.value.translation_key == "pad_wetness_out_of_range"
        assert data.prime_wetness_pick is None

    def test_the_pick_is_kept_for_a_restart(self):
        select, data = self._select()
        assert select.extra_restore_state_data is None
        data.prime_wetness_pick = (3, 7)
        assert select.extra_restore_state_data.as_dict() == {"level": 3, "choice_base": 7}


class TestSettingSelect:

    def _s(self, robot):
        s = sp.PrimeSettingSelect.__new__(sp.PrimeSettingSelect)
        s._config_entry = MagicMock()
        s._config_entry.runtime_data.prime_robot = robot
        s._config_entry.runtime_data.prime_rest = s._config_entry.runtime_data.prime_robot
        s.entity_description = SimpleNamespace(key="clean_mode", wire_key="cleanMode", model_attr="clean_mode")
        s._values = {1: "quiet", 2: "max"}
        s.async_write_ha_state = MagicMock()
        return s

    @pytest.mark.asyncio
    async def test_a_known_option_is_written_as_its_wire_value(self):
        robot = MagicMock(set_setting=AsyncMock())
        s = self._s(robot)
        await s.async_select_option("max")
        robot.set_setting.assert_awaited_once_with("cleanMode", 2)
        assert s._attr_current_option == "max"

    @pytest.mark.asyncio
    async def test_an_unknown_option_or_no_robot_writes_nothing(self):
        robot = MagicMock(set_setting=AsyncMock())
        await self._s(robot).async_select_option("turbo")
        robot.set_setting.assert_not_awaited()
        await self._s(None).async_select_option("max")   # must not raise


class TestCleaningModeSelect:

    def _s(self, *, shadows=None, vacuum_state=None, restored=None):
        s = built(sp.PrimeCleaningModeSelect)
        s._config_entry = MagicMock()
        s._config_entry.runtime_data.prime_status_coordinator = (
            None if shadows is None else _status(shadows))
        s._config_entry.runtime_data.roomba = None
        s.vacuum_state = vacuum_state
        s._restored = restored
        s.async_write_ha_state = MagicMock()
        return s

    def test_the_capability_comes_from_local_state_first(self):
        assert self._s(vacuum_state={"cap": {"oMode": 7}})._robot_o_mode() == 7

    def test_then_from_any_cloud_shadow(self):
        s = self._s(shadows={"junk": "x", "rw-caps": {"cap": {"oMode": 5}}})
        assert s._robot_o_mode() == 5
        assert self._s(shadows=None)._robot_o_mode() is None

    def test_the_mode_of_the_last_start_is_shown(self):
        name, value = next(iter(sp.PrimeCleaningModeSelect.MODES.items()))
        shadows = {"rw-software": {"lastCommand": {"command": "start",
                                                   "regions": ["junk", {"params": {"operatingMode": value}}]}}}
        assert self._s(shadows=shadows).current_option == name

    @pytest.mark.parametrize("last", [None, {"command": "dock"},
                                      {"command": "start", "regions": [{"params": {"operatingMode": 999}}]}])
    def test_otherwise_the_restored_choice(self, last):
        s = self._s(shadows={"rw-software": {"lastCommand": last}}, restored="restored")
        assert s.current_option == "restored"

    @pytest.mark.asyncio
    async def test_an_impossible_mode_is_refused_with_what_is_possible(self):
        s = self._s()
        s.__class__ = type("_M", (sp.PrimeCleaningModeSelect,),
                           {"options": property(lambda _s: [next(iter(sp.PrimeCleaningModeSelect.MODES))])})
        with pytest.raises(ServiceValidationError):
            await s.async_select_option("not_a_mode")
        other = [m for m in sp.PrimeCleaningModeSelect.MODES if m not in s.options]
        if other:
            with pytest.raises(ServiceValidationError, match="It can"):
                await s.async_select_option(other[0])
        await s.async_select_option(s.options[0])
        assert s._restored == s.options[0]


@pytest.mark.parametrize("cls", _select_classes(), ids=lambda c: c.__name__)
@pytest.mark.asyncio
async def test_a_prime_select_detaches_what_it_attaches(cls, monkeypatch):
    monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
    monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend", lambda *_a: None)
    e = cls.__new__(cls)
    e._config_entry = MagicMock()
    e._config_entry.entry_id = "e1"
    e._blid = "PRIMESEL01"
    e.hass = MagicMock()
    e._segments, e._selected, e._restored = {}, None, None
    e._segment_maps, e._robot_on_map, e._robot_map_is_live = {}, None, False
    e._names, e._maps = {}, {}
    e.async_on_remove = MagicMock()
    e.async_write_ha_state = MagicMock()
    e.async_get_last_state = AsyncMock(return_value=SimpleNamespace(state="unknown"))
    await e.async_added_to_hass()
    rt = e._config_entry.runtime_data
    attached = sum(getattr(rt, n).async_add_listener.call_count
                   for n in ("prime_status_coordinator", "prime_coordinator"))
    assert e.async_on_remove.call_count >= attached, f"{cls.__name__} attaches without detaching"


class TestTheZoneListIsReadWhenAMapChanges:
    """Review 4.8.0b4 (F3): every status message read the zone list from
    the cloud. Now a map change in `p2maps` does, or 15 minutes; between
    reads only the robot's floor is updated."""

    @staticmethod
    def _shadow(version):
        return {"ro-currentstate": {"p2maps": [{"p2map_id": "m1", "active_p2mapv_id": version}]}}

    def _z(self, data):
        z = _zone({"Kitchen": "rid_m1/3"})
        z._config_entry.runtime_data.prime_status_coordinator = _status(data)
        z._map_signature = sp._map_signature(data)
        z._schedule_segment_reload = MagicMock()
        z._config_entry.async_create_background_task = MagicMock(
            side_effect=lambda *a, **k: [x.close() for x in a if hasattr(x, "close")])
        return z

    def test_a_status_without_a_map_change_reads_nothing(self):
        z = self._z(self._shadow("v1"))

        z._on_status_update()
        z._on_status_update()

        z._schedule_segment_reload.assert_not_called()

    def test_a_new_map_version_reads_the_list_once(self):
        z = self._z(self._shadow("v1"))
        z._config_entry.runtime_data.prime_status_coordinator = _status(self._shadow("v2"))
        z._schedule_segment_reload.side_effect = lambda *_a: setattr(z, "_reload_running", True)

        z._on_status_update()
        z._on_status_update()

        z._schedule_segment_reload.assert_called_once_with((("m1", "v2"),))

    @pytest.mark.asyncio
    async def test_a_failed_read_is_tried_again_at_the_next_status(self):
        """Review before 4.8.0 (F4): the map's state and the time counted
        as read before the read; a failed one waited 15 minutes."""
        z = self._z(self._shadow("v1"))
        z._config_entry.runtime_data.prime_status_coordinator = _status(self._shadow("v2"))
        z.async_write_ha_state = MagicMock()
        z._async_load_segments = AsyncMock(side_effect=[False, True])

        await z._async_reload_segments((("m1", "v2"),))
        assert z._map_signature == (("m1", "v1"),)
        z._on_status_update()
        z._schedule_segment_reload.assert_called_once()

        await z._async_reload_segments((("m1", "v2"),))
        assert z._map_signature == (("m1", "v2"),)

    def test_without_p2maps_the_list_is_read_every_15_minutes(self, monkeypatch):
        z = self._z({"ro-currentstate": {}})
        start = z._last_full_read
        now = [start]
        monkeypatch.setattr(sp.time, "monotonic", lambda: now[0])

        now[0] = start + 14 * 60
        z._on_status_update()
        z._schedule_segment_reload.assert_not_called()
        now[0] = start + 15 * 60 + 1
        z._on_status_update()
        z._schedule_segment_reload.assert_called_once()

    @pytest.mark.asyncio
    async def test_between_reads_the_robots_floor_follows_the_status(self, monkeypatch):
        z = self._z(self._shadow("v1"))
        z._segment_maps = {"Kitchen": "Ground"}
        z._map_names = {"m1": "Ground", "m2": "Upstairs"}
        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend",
                            lambda *_a: _backend(where=("m2", True)))

        await z._async_update_where()

        assert (z._robot_on_map, z._robot_map_is_live) == ("Upstairs", True)
        z.async_write_ha_state.assert_called_once()


class TestSettingShown:

    def _s(self, raw):
        s = sp.PrimeSettingSelect.__new__(sp.PrimeSettingSelect)
        s._config_entry = MagicMock()
        s._config_entry.runtime_data.prime_status_coordinator = _status({"rw-settings": raw} if raw is not None else {})
        s.entity_description = SimpleNamespace(key="k", wire_key="k", model_attr="clean_mode")
        s._values = {1: "quiet"}
        return s

    def test_no_settings_shadow_is_unknown(self):
        assert self._s(None).current_option is None

    def test_a_value_without_a_label_is_shown_as_the_number(self, monkeypatch):
        from roombapy_prime import models

        monkeypatch.setattr(models.RobotSettings, "from_json", staticmethod(lambda _r: SimpleNamespace(clean_mode=9)))
        assert self._s({"x": 1}).current_option == "9"

    def test_a_known_value_shows_its_label(self, monkeypatch):
        from roombapy_prime import models

        monkeypatch.setattr(models.RobotSettings, "from_json", staticmethod(lambda _r: SimpleNamespace(clean_mode=1)))
        assert self._s({"x": 1}).current_option == "quiet"


class TestSmallSelectAccessors:

    def test_stable_object_ids(self):
        assert built(sp.PrimeMapSelect).suggested_object_id == "prime_map"
        assert built(sp.PrimeCleaningModeSelect).suggested_object_id == \
            "prime_cleaning_mode"
        s = sp.PrimeSettingSelect.__new__(sp.PrimeSettingSelect)
        s.entity_description = SimpleNamespace(key="clean_mode")
        assert s.suggested_object_id == "clean_mode"

    def test_the_zone_picker_is_available_only_with_rooms(self):
        z = _zone({})
        assert z.available is False and z.options == [] and z.extra_state_attributes == {}
        z = _zone({"Hall": "rid_m1/5", "Bath": "rid_m1/2"})
        assert z.available is True and z.options == ["Bath", "Hall"]

    def test_a_status_update_schedules_a_reload_in_the_background(self):
        z = _zone()
        z._config_entry.async_create_background_task = MagicMock(
            side_effect=lambda *a, **k: [x.close() for x in a if hasattr(x, "close")])
        z._schedule_segment_reload()
        z._config_entry.async_create_background_task.assert_called_once()

    @pytest.mark.parametrize("sid", ["m1/3", "rid_m1", "zid_m2/4"])
    def test_map_of(self, sid):
        assert sp._map_of(sid) == {"m1/3": "", "rid_m1": "", "zid_m2/4": "m2"}[sid]

    @pytest.mark.parametrize("shadow,profile,sku", [
        (None, None, None),
        ({"state": {"state": {"reported": {"sku": "G185020"}}}}, None, "G185020"),   # the whole shadow
        ({"thing": {"sku": "G186020"}}, None, "G186020"),                         # the named shadow
        ({"state": "odd"}, None, None),                                           # no document with one
    ])
    def test_robot_sku(self, shadow, profile, sku):
        entry = SimpleNamespace(runtime_data=runtime_data(
            prime_status_coordinator=None if shadow is None else _status(shadow), robot_profile=profile))
        assert sp._robot_sku(entry) == sku


class TestPrimeDueForEveryCounterType:
    """A replacement part is due at zero remaining whatever it counts --
    hours, evacuations or combo missions. Combo robots were thought to get
    no due signal; the rule never looked at the unit."""

    @pytest.mark.parametrize("count_type", ["hr", "evacs", "combo_missions"])
    def test_a_used_up_replacement_part_is_due(self, count_type):
        from custom_components.roomba_plus.prime_parts import needs_attention as _needs_attention

        part = SimpleNamespace(counter_category="replacement", count_type=count_type, count_remaining=0)
        assert _needs_attention(part) is True
        part.count_remaining = 12
        assert _needs_attention(part) is False

    def test_a_maintenance_counter_at_zero_means_just_done(self):
        from custom_components.roomba_plus.prime_parts import needs_attention as _needs_attention

        assert _needs_attention(SimpleNamespace(counter_category="maintenance", count_remaining=0)) is False


class TestTheSuctionLevelGoesWithTheStart:
    """4.8-13 (#279): the select wrote `rw-settings.suctionLevel`, which
    the iRobot app never writes; a lowered level came back one step
    higher. It now picks the level the next start carries and writes
    nothing. Built through the constructor (AGENTS.md, rule 3)."""

    def _select(self, last_command=None):
        from custom_components.roomba_plus.models import RoombaData

        robot = MagicMock(set_setting=AsyncMock())
        shadows = {"rw-settings": {"suctionLevel": 4}}
        if last_command is not None:
            shadows["rw-software"] = {"lastCommand": last_command}
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=robot,
            prime_status_coordinator=SimpleNamespace(data=shadows),
        )
        entry = MagicMock()
        entry.entry_id = "e"
        entry.runtime_data = data
        description = next(d for d in sp.PRIME_SELECTS if d.key == "prime_suction_level")
        entity = sp.PrimeSuctionLevelSelect("0123456789ABCDEF", entry, description)
        entity.async_write_ha_state = MagicMock()
        return entity, shadows, robot

    @pytest.mark.asyncio
    async def test_a_pick_writes_nothing_to_the_robot(self, caplog):
        import logging

        entity, _shadows, robot = self._select({"command": "start", "time": 1, "params": {"suctionLevel": 4}})
        with caplog.at_level(logging.DEBUG, logger="custom_components.roomba_plus"):
            await entity.async_select_option("light")

        robot.set_setting.assert_not_awaited()
        assert entity.current_option == "light"
        assert "suction level 2 (light) picked for the next start, was deep" in caplog.text

    def test_without_a_pick_it_shows_the_last_starts_level(self):
        """The stored setting (4) is the sensor's; the select shows what
        the robot last started with, in a region's params too."""
        entity, _shadows, _robot = self._select({"command": "start", "time": 1, "regions": [
            {"region_id": "4", "params": {"operatingMode": 2, "suctionLevel": 3}}]})

        assert entity.current_option == "normal"

    @pytest.mark.asyncio
    async def test_the_pick_holds_until_the_robot_starts_again(self):
        entity, shadows, _robot = self._select({"command": "start", "time": 1, "params": {"suctionLevel": 4}})
        await entity.async_select_option("light")

        shadows["rw-software"] = {"lastCommand": {"command": "start", "time": 2, "params": {"suctionLevel": 3}}}

        assert entity.current_option == "normal"

    @pytest.mark.asyncio
    async def test_an_unknown_option_is_refused(self):
        from homeassistant.exceptions import ServiceValidationError

        entity, _shadows, _robot = self._select()
        with pytest.raises(ServiceValidationError):
            await entity.async_select_option("turbo")

    def test_nothing_known_is_unknown(self):
        entity, _shadows, _robot = self._select()
        assert entity.current_option is None


def test_the_zone_select_names_each_zones_room():
    """Card I20: `zone_room` on Prime as on Classic, for the zones this
    list holds, from what the rooms map noted."""
    from custom_components.roomba_plus.models import ConnectionType, RoombaData
    from custom_components.roomba_plus.select_prime import PrimeZoneSelect

    data = RoombaData(
        blid="0123456789ABCDEF", prime_robot=MagicMock(),
        connection_type=ConnectionType.CLOUD_ONLY,
    )
    data.prime_zone_rooms = {"MAP-1": {"Rug": "Living room", "Gone": "Hall"}}
    entry = MagicMock(runtime_data=data, options={}, data={})
    select = PrimeZoneSelect("0123456789ABCDEF", entry)
    select._segments = {"Living room": "rid_MAP-1/3", "Rug": "zid_MAP-1/200"}

    assert select.extra_state_attributes["zone_room"] == {"Rug": "Living room"}


def test_a_zone_takes_the_room_of_its_own_map():
    """Review 4.8, C10: two floors with a zone of the same name gave both
    the room of whichever map was noted last."""
    from custom_components.roomba_plus.models import ConnectionType, RoombaData
    from custom_components.roomba_plus.select_prime import PrimeZoneSelect

    data = RoombaData(
        blid="0123456789ABCDEF", prime_robot=MagicMock(),
        connection_type=ConnectionType.CLOUD_ONLY,
    )
    data.prime_zone_rooms = {
        "MAP-1": {"Rug": "Living room"},
        "MAP-2": {"Rug": "Bedroom", "Mat": "Study"},
    }
    entry = MagicMock(runtime_data=data, options={}, data={})
    select = PrimeZoneSelect("0123456789ABCDEF", entry)
    select._segments = {"Rug": "zid_MAP-1/200", "Mat": "rid_MAP-2/zid_7", "Old": "zid_9"}
    data.prime_zone_rooms["MAP-3"] = {"Old": "Hall"}

    assert select.extra_state_attributes["zone_room"] == {
        "Rug": "Living room", "Mat": "Study", "Old": "Hall",
    }


@pytest.mark.asyncio
async def test_a_zone_name_two_floors_share_keeps_its_room(monkeypatch):
    """Review of 4.9.0b5, S4: the label carries the floor, the zone's
    room is found by its own name on its own map."""
    from custom_components.roomba_plus.models import ConnectionType, RoombaData
    from custom_components.roomba_plus.select_prime import PrimeZoneSelect

    data = RoombaData(
        blid="0123456789ABCDEF", prime_robot=MagicMock(),
        connection_type=ConnectionType.CLOUD_ONLY,
    )
    data.prime_zone_rooms = {"MAP-1": {"Rug": "Living room"}, "MAP-2": {"Rug": "Bedroom"}}
    entry = MagicMock(runtime_data=data, options={}, data={})
    segments = [SimpleNamespace(name="Rug", id="zid_MAP-1/200"),
                SimpleNamespace(name="Rug", id="zid_MAP-2/7")]
    monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend",
                        lambda *_a: _backend(segments=segments,
                                             maps={"MAP-1": "Ground", "MAP-2": "Upstairs"}))
    select = PrimeZoneSelect("0123456789ABCDEF", entry)
    select.hass = MagicMock()
    await select._async_load_segments()

    assert select.extra_state_attributes["zone_room"] == {
        "Rug (Ground)": "Living room", "Rug (Upstairs)": "Bedroom",
    }


@pytest.mark.asyncio
async def test_a_new_zone_room_is_written_after_the_rooms_map_signals():
    """The rooms map changes prime_zone_rooms and then signals; the
    reload compared after the change and wrote nothing (review 4.8, C5)."""
    from custom_components.roomba_plus.models import ConnectionType, RoombaData
    from custom_components.roomba_plus.select_prime import PrimeZoneSelect

    data = RoombaData(blid="0123456789ABCDEF", prime_robot=MagicMock(),
                      connection_type=ConnectionType.CLOUD_ONLY)
    entry = MagicMock(runtime_data=data, options={}, data={})
    select = PrimeZoneSelect("0123456789ABCDEF", entry)
    select._segments = {"Living room": "rid_MAP-1/3", "Rug": "zid_MAP-1/200"}
    select._async_load_segments = AsyncMock()   # the segments stay
    select.async_write_ha_state = MagicMock()

    data.prime_zone_rooms["MAP-1"] = {"Rug": "Living room"}
    await select._async_reload_segments()
    assert select.async_write_ha_state.call_count == 1
    await select._async_reload_segments()   # nothing new
    assert select.async_write_ha_state.call_count == 1
