"""Consolidated domain test file (TEST-REORG).

Merged by the v2.8.x test reorganisation from multiple version-named
test files; see git history for provenance.
"""


from __future__ import annotations


import json
import re
from pathlib import Path
import pytest
from unittest.mock import MagicMock
import pathlib
from tests.clients import classic_client


_ROOT = Path(__file__).parent.parent / "custom_components" / "roomba_plus"
_STRINGS = _ROOT / "strings.json"
_TRANSLATIONS = _ROOT / "translations"
_TRANSLATION_LOCALES = ["de", "en", "es", "fr", "it", "nl", "pt", "pl"]
TRANS_DIR = Path(__file__).parent.parent / "custom_components" / "roomba_plus" / "translations"
ASCII_KEY_RE = re.compile(r'^[a-z0-9_]+$')
# Words that are genuinely identical across languages. "Filter" is the
# German, Dutch and English spelling of the same word -- flagging it as
# untranslated would push someone towards inventing a worse German word
# to satisfy the check.
LANG_NEUTRAL = {"SNR", "Status", "Mission – ID", "{name}", "Filter", "Filtro", "Filtr"}
TRANSLATIONS_DIR = (
    Path(__file__).parent.parent
    / "custom_components" / "roomba_plus" / "translations"
)


def _load_strings_exception_keys() -> set[str]:
    with open(_STRINGS) as f:
        d = json.load(f)
    return set(d.get("exceptions", {}).keys())


def _slugify(text: str) -> str:
    """Minimal slug — mirrors HA's homeassistant.util.slugify behaviour."""
    import unicodedata
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^\w\s-]", "", text).strip().lower()
    return re.sub(r"[\s_-]+", "_", text)


def _load_translations() -> dict[str, dict]:
    data = {}
    for path in TRANS_DIR.glob("*.json"):
        data[path.stem] = json.loads(path.read_text())
    return data


def _entity_sensor_keys(translations: dict) -> dict[str, dict[str, str]]:
    """Return {lang: {translation_key: name}} for sensor domain."""
    result = {}
    for lang, blob in translations.items():
        names = {}
        for domain in ("sensor", "binary_sensor", "switch", "select", "button", "image"):
            for key, entry in blob.get("entity", {}).get(domain, {}).items():
                if "name" in entry:
                    names[key] = entry["name"]
        result[lang] = names
    return result


def _make_entity(vacuum_state: dict):
    """Build a minimal IRobotEntity-like object with the given MQTT state."""
    from custom_components.roomba_plus.entity import IRobotEntity
    entity = object.__new__(IRobotEntity)
    entity._blid = "test"
    entity._roomba = classic_client()
    # vacuum_state is normally set in __init__ via roomba_reported_state(roomba).
    # Set it directly since we bypass __init__ with object.__new__.
    entity.vacuum_state = vacuum_state
    return entity


def _find_desc(key: str):
    """Return the RoombaSensorDescription with the given key."""
    from custom_components.roomba_plus.sensor import SENSORS
    for desc in SENSORS:
        if desc.key == key:
            return desc
    return None


class TestExceptionTranslationKeys:
    """All translation_key= values used in raises must be defined in strings.json."""


    def test_new_v24_keys_present_in_strings(self):
        """Explicitly verify all keys added in v2.4.0."""
        defined = _load_strings_exception_keys()
        for key in (
            "entity_not_found",
            "maintenance_store_unavailable",
            "no_valid_segments",
            "config_entry_not_found",
        ):
            assert key in defined, f"v2.4.0 exception key '{key}' missing from strings.json"

    def test_new_v24_keys_have_message_field(self):
        """Each new key must have a 'message' field."""
        with open(_STRINGS) as f:
            d = json.load(f)
        exceptions = d.get("exceptions", {})
        for key in (
            "entity_not_found",
            "maintenance_store_unavailable",
            "no_valid_segments",
            "config_entry_not_found",
        ):
            assert "message" in exceptions.get(key, {}), (
                f"exceptions.{key} in strings.json is missing the 'message' field"
            )

    def test_entity_not_found_message_has_placeholder(self):
        """entity_not_found message must contain {entity_id} placeholder."""
        with open(_STRINGS) as f:
            d = json.load(f)
        msg = d["exceptions"]["entity_not_found"]["message"]
        assert "{entity_id}" in msg, (
            "entity_not_found message must contain {entity_id} placeholder"
        )

    def test_no_valid_segments_message_has_no_placeholders(self):
        """no_valid_segments is raised without translation_placeholders — no {} in message."""
        with open(_STRINGS) as f:
            d = json.load(f)
        msg = d["exceptions"]["no_valid_segments"]["message"]
        # Should not have format placeholders (no cloud data to fill them)
        assert "{" not in msg or "—" in msg, (
            "no_valid_segments message should not contain format placeholders"
        )


    @pytest.mark.parametrize("locale", _TRANSLATION_LOCALES)
    def test_translation_messages_are_non_empty(self, locale: str):
        """All exception messages in every locale must be non-empty strings."""
        path = _TRANSLATIONS / f"{locale}.json"
        with open(path) as f:
            d = json.load(f)
        exceptions = d.get("exceptions", {})
        for key, val in exceptions.items():
            msg = val.get("message", "")
            assert msg, f"translations/{locale}.json exceptions.{key}.message is empty"


class TestTranslationNullValues:
    """Guard against null values in translation files that crash HA 2026.6+.

    HA 2026.6 tightened _validate_placeholders to call string.Formatter().parse()
    on every translation value. A null/None value causes:
      TypeError: expected str, got NoneType
    crashing the entire integration on startup before async_setup_entry runs.

    Root cause in v2.4.0: schedule_suboptimal issue had "fix_flow": null.
    Fix: never store null values in translation files.
    """

    @pytest.mark.parametrize("locale", _TRANSLATION_LOCALES)
    def test_no_null_values_in_translation_file(self, locale: str):
        """Every value in every translation file must be a non-null string."""
        path = _TRANSLATIONS / f"{locale}.json"
        with open(path) as f:
            d = json.load(f)

        def _check_no_nulls(obj, path: str) -> list[str]:
            nulls = []
            if isinstance(obj, dict):
                for k, v in obj.items():
                    nulls.extend(_check_no_nulls(v, f"{path}.{k}"))
            elif isinstance(obj, list):
                for i, v in enumerate(obj):
                    nulls.extend(_check_no_nulls(v, f"{path}[{i}]"))
            elif obj is None:
                nulls.append(path)
            return nulls

        nulls = _check_no_nulls(d, f"{locale}")
        assert not nulls, (
            f"translations/{locale}.json contains null values that will crash "
            f"HA 2026.6+ translation loader: {nulls}"
        )

    def test_no_null_values_in_strings_json(self):
        """strings.json must contain no null values."""
        with open(_STRINGS) as f:
            d = json.load(f)

        def _check(obj, path):
            nulls = []
            if isinstance(obj, dict):
                for k, v in obj.items():
                    nulls.extend(_check(v, f"{path}.{k}"))
            elif isinstance(obj, list):
                for i, v in enumerate(obj):
                    nulls.extend(_check(v, f"{path}[{i}]"))
            elif obj is None:
                nulls.append(path)
            return nulls

        nulls = _check(d, "strings.json")
        assert not nulls, (
            f"strings.json contains null values that will crash "
            f"HA 2026.6+ translation loader: {nulls}"
        )

    def test_ha_translation_validator_simulation(self):
        """Simulate exactly what HA 2026.6 _validate_placeholders does."""
        import string as _string

        with open(_STRINGS) as f:
            d = json.load(f)

        def _flatten(obj, prefix=""):
            items = {}
            if isinstance(obj, dict):
                for k, v in obj.items():
                    items.update(_flatten(v, f"{prefix}.{k}" if prefix else k))
            elif isinstance(obj, list):
                for i, v in enumerate(obj):
                    items.update(_flatten(v, f"{prefix}[{i}]"))
            else:
                items[prefix] = obj
            return items

        flat = _flatten(d)
        errors = []
        for key, val in flat.items():
            if val is not None:  # HA skips None? — No, it doesn't in 2026.6
                try:
                    list(_string.Formatter().parse(str(val) if not isinstance(val, str) else val))
                except (TypeError, ValueError) as e:
                    errors.append(f"{key}={val!r}: {e}")
            else:
                errors.append(f"{key}=None: would raise TypeError in HA 2026.6 translation loader")
        assert not errors, f"strings.json has values that crash HA translation loader: {errors}"


# hassfest's own rule (script/hassfest/translations.py,
# RE_PLACEHOLDER_IN_SINGLE_QUOTES). The frontend formats strings as ICU
# messages, where an apostrophe directly before "{" starts a quoted literal:
# "'{command}'" renders the braces instead of the value. hassfest only
# checks strings.json and en.json; the other locales break the same way, so
# all of them are held to it.
_HASSFEST_SINGLE_QUOTED_PLACEHOLDER = re.compile(r"'{\w+}'")


def _single_quoted_placeholders(obj, prefix: str = "") -> list[str]:
    if isinstance(obj, dict):
        return [
            hit
            for k, v in obj.items()
            for hit in _single_quoted_placeholders(v, f"{prefix}.{k}" if prefix else k)
        ]
    if isinstance(obj, str) and _HASSFEST_SINGLE_QUOTED_PLACEHOLDER.search(obj):
        return [f"{prefix}: {obj}"]
    return []


class TestNoPlaceholderInSingleQuotes:
    """hassfest rejected two exception messages in CI because they
    wrapped their placeholder in single quotes."""

    @pytest.mark.parametrize(
        "path",
        [_STRINGS] + [_TRANSLATIONS / f"{loc}.json" for loc in _TRANSLATION_LOCALES],
        ids=lambda p: p.name,
    )
    def test_no_placeholder_in_single_quotes(self, path: Path) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert not _single_quoted_placeholders(data)

    def test_the_rule_catches_the_original_message(self) -> None:
        original = {"exceptions": {"command_not_delivered": {"message": (
            "The '{command}' command was not accepted for delivery"
        )}}}
        assert _single_quoted_placeholders(original)


class TestTranslationKeyFormat:
    """All translation keys must be ASCII a-z/0-9/underscore."""

    def test_sensor_description_keys_are_ascii(self):
        from custom_components.roomba_plus.sensor import SENSORS as SENSOR_DESCRIPTIONS
        bad = []
        for desc in SENSOR_DESCRIPTIONS:
            tk = getattr(desc, "translation_key", None) or desc.key
            if not ASCII_KEY_RE.match(tk):
                bad.append(f"sensor/{tk!r}")
        assert not bad, f"Non-ASCII translation keys:\n" + "\n".join(bad)

    def test_all_translation_file_keys_are_ascii(self):
        translations = _load_translations()
        bad = []
        for lang, blob in translations.items():
            for domain in ("sensor", "binary_sensor", "switch", "select", "button"):
                for key in blob.get("entity", {}).get(domain, {}):
                    if not ASCII_KEY_RE.match(key):
                        bad.append(f"{lang}/{domain}/{key!r}")
        assert not bad, f"Non-ASCII keys in translation files:\n" + "\n".join(bad)


class TestSlugStability:
    """Slugifying any translated name must not produce a different result
    across languages — i.e. the English slug must equal the non-English slug
    when both are slugified.  This catches cases where HA would generate
    locale-specific entity_ids."""

    def test_translated_names_slugify_consistently(self):
        translations = _load_translations()
        by_lang = _entity_sensor_keys(translations)
        en_names = by_lang.get("en", {})
        bad = []
        for lang, names in by_lang.items():
            if lang == "en":
                continue
            for key, name in names.items():
                if name in LANG_NEUTRAL:
                    continue
                en_name = en_names.get(key, "")
                en_slug = _slugify(en_name)
                loc_slug = _slugify(name)
                # They SHOULD differ (that's the point of translation), but
                # neither slug must contain non-ASCII after slugify — that
                # would indicate a character that survives NFKD but is not
                # ASCII, which HA drops silently and may produce collisions.
                if not ASCII_KEY_RE.match(loc_slug.replace(" ", "_")):
                    bad.append(
                        f"{lang}/{key}: {name!r} → slug {loc_slug!r} contains non-ASCII"
                    )
                # The translation key itself (= entity_id suffix) is always
                # the EN key, never the translated slug.  Verify the key is
                # not accidentally the translated slug.
                if loc_slug == key and en_slug != key:
                    bad.append(
                        f"{lang}/{key}: translated slug matches key — possible locale collision"
                    )
        assert not bad, "Slug stability issues:\n" + "\n".join(bad)


class TestGermanSpelling:
    """4.9.2: "Bursten" and "Verschleissrate" stood in the wear sensors.
    The entity ids keep their spelling: Home Assistant writes ü as u and
    ß as ss."""

    def test_wear_rates(self):
        sensors = _load_translations()["de"]["entity"]["sensor"]
        assert sensors["brush_wear_rate"]["name"] == "Wartung – Bürsten Verschleißrate"

    def test_no_word_lost_its_umlaut_or_eszett(self):
        text = (_TRANSLATIONS / "de.json").read_text(encoding="utf-8")
        assert re.findall(r"Bursten|[Vv]erschleiss", text) == []


class TestNoHardcodedNonEnglishNames:
    """No translation file for a non-English language should use the
    English string verbatim (except known-neutral abbreviations).
    This catches missing translations early."""

    def test_no_missing_translations_in_de(self):
        translations = _load_translations()
        en_names = _entity_sensor_keys(translations).get("en", {})
        de_names = _entity_sensor_keys(translations).get("de", {})
        bad = []
        for key, en_name in en_names.items():
            de_name = de_names.get(key, "")
            if de_name and de_name == en_name and de_name not in LANG_NEUTRAL:
                bad.append(f"  {key}: DE name identical to EN ({en_name!r})")
        assert not bad, (
            "These keys have no German translation (DE == EN):\n" + "\n".join(bad)
        )

    def test_sensor_description_translation_keys_exist_in_strings(self):
        """Every translation_key in SENSORS + CLOUD_HISTORY_SENSORS must be in en.json.

        SC1 (v3.0): CLOUD_RAW_SENSORS removed — deprecated sensors deactivated.
        """
        from custom_components.roomba_plus.sensor import (
            SENSORS as SENSOR_DESCRIPTIONS,
            CLOUD_HISTORY_SENSORS,
        )
        translations = _load_translations()
        en_sensor = translations.get("en", {}).get("entity", {}).get("sensor", {})
        bad = []
        for desc in list(SENSOR_DESCRIPTIONS) + list(CLOUD_HISTORY_SENSORS):
            tk = getattr(desc, "translation_key", None)
            if tk and tk not in en_sensor:
                bad.append(f"  sensor/{tk!r} used in code but missing from en.json")
        assert not bad, "Missing translation entries:\n" + "\n".join(bad)

    def test_strings_json_matches_en_json_for_sensors(self):
        """strings.json entity.sensor must be a superset of en.json entity.sensor.

        TRN6 (v2.7.0): strings.json is the HA-facing contract; en.json is the
        English translation. Any key present in en.json must also be present in
        strings.json to ensure the card editor and translation tools see it.
        """
        import json
        from pathlib import Path
        root = Path(__file__).parent.parent / "custom_components" / "roomba_plus"
        strings = json.loads((root / "strings.json").read_text())
        en = json.loads((root / "translations" / "en.json").read_text())

        strings_keys = set(strings.get("entity", {}).get("sensor", {}).keys())
        en_keys = set(en.get("entity", {}).get("sensor", {}).keys())
        missing = sorted(en_keys - strings_keys)
        assert not missing, (
            f"Keys in en.json but missing from strings.json: {missing}\n"
            "Add them to strings.json entity.sensor."
        )


class TestTranslationKeys:
    NEW_KEYS = [
        "nav_landmark_quality",
        "nav_good_landmarks",
        "optical_dirt_detections",
        "piezo_dirt_detections",
        "nav_orientations",
    ]

    def test_keys_in_en_json(self):
        path = TRANSLATIONS_DIR / "en.json"
        data = json.loads(path.read_text())
        sensor_keys = data["entity"]["sensor"].keys()
        for key in self.NEW_KEYS:
            assert key in sensor_keys, f"Missing {key} in en.json"

    def test_keys_in_strings_json(self):
        path = TRANSLATIONS_DIR.parent / "strings.json"
        data = json.loads(path.read_text())
        sensor_keys = data["entity"]["sensor"].keys()
        for key in self.NEW_KEYS:
            assert key in sensor_keys, f"Missing {key} in strings.json"

    def test_all_8_languages_have_keys(self):
        langs = ["de", "es", "fr", "it", "nl", "pt", "pl"]
        for lang in langs:
            path = TRANSLATIONS_DIR / f"{lang}.json"
            data = json.loads(path.read_text())
            sensor_keys = data["entity"]["sensor"].keys()
            for key in self.NEW_KEYS:
                assert key in sensor_keys, f"Missing {key} in {lang}.json"


# ─────────────────────────────────────────────────────────────────────────────
# PRIVACY-DOC (v3.1.0)
# ─────────────────────────────────────────────────────────────────────────────

class TestPrivacyDoc:
    """PRIVACY-DOC (v3.1.0) — cloud_credentials step must contain privacy statement."""

    LANGS = ["en", "de", "fr", "it", "es", "nl", "pt"]
    PRIVACY_KEYWORDS = ["MQTT", "locally", "local"]  # EN anchor words

    def _load(self, lang: str) -> dict:
        import json, os
        base = os.path.join(
            os.path.dirname(__file__),
            "..", "custom_components", "roomba_plus", "translations"
        )
        with open(os.path.join(base, f"{lang}.json")) as f:
            return json.load(f)

    def test_strings_json_cloud_credentials_contains_mqtt(self):
        """strings.json cloud_credentials description must mention MQTT."""
        import json, os
        path = os.path.join(
            os.path.dirname(__file__),
            "..", "custom_components", "roomba_plus", "strings.json"
        )
        with open(path) as f:
            data = json.load(f)
        desc = data["config"]["step"]["cloud_credentials"]["description"]
        assert "MQTT" in desc, "strings.json privacy statement missing MQTT keyword"

    def test_all_languages_cloud_credentials_description_updated(self):
        """Every translation must have an updated cloud_credentials description."""
        for lang in self.LANGS:
            data = self._load(lang)
            desc = data["config"]["step"]["cloud_credentials"]["description"]
            # Must be substantially longer than the old one-liner (>100 chars)
            assert len(desc) > 100, (
                f"{lang}: cloud_credentials description too short ({len(desc)} chars) "
                "— privacy statement may be missing"
            )


# ─────────────────────────────────────────────────────────────────────────────
# LIFECYCLE-DOC (v3.1.0)
# ─────────────────────────────────────────────────────────────────────────────

class TestLifecycleDoc:
    """LIFECYCLE-DOC (v3.1.0) — verify lifecycle section exists in TROUBLESHOOTING."""

    def test_troubleshooting_contains_lifecycle_section(self):
        """The robot replacement steps live in MIGRATING.md since 4.6.0,
        and TROUBLESHOOTING.md still leads there."""
        import os
        docs = os.path.join(os.path.dirname(__file__), "..", "docs")
        with open(os.path.join(docs, "MIGRATING.md")) as f:
            content = f.read()
        assert "Replacing or selling a robot" in content
        assert "Factory reset" in content
        assert "format=export" in content
        # The entry is on the setup page since the guide was split (4.8-6).
        with open(os.path.join(docs, "troubleshooting", "setup-and-connection.md")) as f:
            assert "MIGRATING.md#replacing-or-selling-a-robot" in f.read()


class TestLocalesAreActuallyTranslated:
    """@dixi83 sent a one-line PR fixing a Dutch label. Looking at the
    file around it turned up **36 long strings still in English** across
    five locales — config dialogs, service descriptions, and six
    exception messages a user sees when something goes wrong.

    Nothing caught them, because the key check passes: every locale had
    every key. Structural completeness and translation are different
    properties, and only one was being measured.
    """

    def test_no_locale_leaves_long_strings_in_english(self):
        import subprocess
        import sys

        result = subprocess.run(
            [sys.executable, "scripts/check_translations.py"],
            capture_output=True, text=True,
        )

        assert "Untranslated values found" not in result.stdout, result.stdout
        assert result.returncode == 0

    def test_the_allow_list_stays_short(self):
        """A long allow-list turns this check off by attrition, which is
        how the originals survived."""
        from importlib import util
        import pathlib

        spec = util.spec_from_file_location(
            "ct", pathlib.Path("scripts/check_translations.py")
        )
        module = util.module_from_spec(spec)
        spec.loader.exec_module(module)

        assert len(module.IDENTICAL_IS_FINE) <= 20

    def test_the_threshold_is_justified(self):
        """26 characters, set from the shortest real miss found when
        this was written — not picked to make the check pass."""
        from importlib import util
        import pathlib

        spec = util.spec_from_file_location(
            "ct", pathlib.Path("scripts/check_translations.py")
        )
        module = util.module_from_spec(spec)
        spec.loader.exec_module(module)

        assert module.UNTRANSLATED_MIN_LENGTH <= 26


def _is_tier_pair(keys: list[str]) -> bool:
    """`x` and `prime_x` may share a name, and should.

    They are the Classic and Prime forms of one concept, and a robot
    only ever has one of them -- so a user sees a single "Firmware
    version" either way. Giving them different names would be the bug.

    This is deliberately narrow: it collapses the `prime_` prefix and
    nothing else, so two genuinely different entities that happen to
    collide still fail. That is how the Spanish bin/tank pair was
    found -- `bin_present` and `mop_tank_present_direct` both read
    "Depósito presente", on Combo robots that carry both.
    """
    stripped = {_SAME_CONCEPT.get(k, k.removeprefix("prime_")) for k in keys}
    return len(stripped) == 1


#: Classic and Prime forms of one concept whose keys differ by more than
#: the prefix (4.8-3 gave them one name).
_SAME_CONCEPT = {"prime_empty_bin": "evac"}


class TestEntityNamesAreDistinctWithinAPlatform:
    """Two entities on one platform must not share a display name.

    `image.map` and `image.cleaning_map` were BOTH called "Cleaning
    map" -- in seven of the eight locales. @pk-1966 reported that "the
    cleaning map just shows a dot in a blank white space" and was
    right to call it that: it is the name the interface gave him. He
    then spent a round trying to work out how it differed from the
    coverage map, which is a question the names made unanswerable.

    A duplicate name is worse than a bad name. A bad one teaches you
    something once; a duplicate makes two things indistinguishable in
    every dropdown, automation picker and dashboard editor.
    """

    def test_no_platform_has_two_entities_with_the_same_name(self):
        offenders = []
        for path in sorted((_ROOT / "translations").glob("*.json")):
            entities = json.loads(path.read_text(encoding="utf-8")).get("entity", {})
            for platform, keys in entities.items():
                names: dict[str, list[str]] = {}
                for key, value in keys.items():
                    name = value.get("name") if isinstance(value, dict) else None
                    if name:
                        names.setdefault(name, []).append(key)
                for name, sharing in names.items():
                    if len(sharing) > 1 and not _is_tier_pair(sharing):
                        offenders.append(
                            f"{path.stem}/{platform}: {sharing} all called {name!r}"
                        )

        assert not offenders, "Duplicate entity names:\n  " + "\n  ".join(offenders)

    def test_every_locale_names_the_same_image_entities(self):
        """A locale missing one is how a duplicate hides: the entity
        falls back to its key and looks distinct in English only."""
        reference = set(
            json.loads((_ROOT / "translations" / "en.json").read_text(encoding="utf-8"))
            ["entity"]["image"]
        )
        for path in sorted((_ROOT / "translations").glob("*.json")):
            keys = set(
                json.loads(path.read_text(encoding="utf-8"))["entity"]["image"]
            )
            assert keys == reference, f"{path.stem} image keys differ from en"


class TestImageNamesMatchWhatEachTierGets:
    """The five image keys are not evenly split between the tiers, and
    a name has to be honest for every tier that uses it.

    Prime (CLOUD_ONLY):  raw_map, rooms_map, cleaning_map
    Classic:             map, coverage_map, rooms_map

    Only `rooms_map` is shared -- and it does NOT behave the same on
    both. Classic's is a static room-polygon image; Prime's carries
    the live coverage/trajectory layers too, because the map card
    takes one raster source rather than a stack of entities. So it was
    briefly called "Room layout", which promised a staticness only one
    tier has.
    """

    @staticmethod
    def _names(locale: str = "en") -> dict[str, str]:
        path = _ROOT / "translations" / f"{locale}.json"
        return {
            key: value["name"]
            for key, value in json.loads(path.read_text(encoding="utf-8"))
            ["entity"]["image"].items()
        }

    def test_the_shared_key_does_not_promise_static(self):
        """`rooms_map` renders on both tiers and is live on one."""
        for locale in ("en", "de"):
            name = self._names(locale)["rooms_map"].lower()
            for promise in ("layout", "static", "aufteilung", "statisch"):
                assert promise not in name, (
                    f"{locale}: rooms_map is called {name!r}, which claims a "
                    "staticness Prime's version does not have"
                )

    def test_coverage_says_what_it_measures(self):
        """"Coverage map" read as "which rooms are done". It is a
        heatmap of driven-over cells -- traffic, not completion --
        which is what @pk-1966 could not reconcile against the room
        map. The word has to be in the name."""
        for locale, word in (("en", "heatmap"), ("de", "heatmap")):
            assert word in self._names(locale)["coverage_map"].lower()

    def test_the_two_live_images_are_not_called_the_same_thing(self):
        """`map` (Classic) and `cleaning_map` (Prime) were both
        "Cleaning map" in seven of eight locales. No robot has both,
        but every document, dashboard and support answer had to."""
        for path in sorted((_ROOT / "translations").glob("*.json")):
            names = self._names(path.stem)
            assert names["map"] != names["cleaning_map"], path.stem


class TestStringsJsonAgreesWithEnglish:
    """`strings.json` and `translations/en.json` must not disagree.

    Home Assistant serves `translations/en.json` to English users;
    `strings.json` is the source the other locales are generated from
    and what a developer reads. When they diverge, the file everyone
    looks at is not the file anyone sees.

    Found by @mdarocha (PR #100) while settling a naming question: he
    assumed `prime_part_dirt_bag` and `part_dirt_bag` disagreed with
    each other. They did not — `strings.json` disagreed with all eight
    shipped locales, which already said "Dust Bag".

    The duplicate-name check added in a43 could not see this: it
    compares entities within one platform in one file, and this is the
    same entity across two files.
    """

    @staticmethod
    def _mismatches():
        import json

        strings = json.loads(_STRINGS.read_text(encoding="utf-8"))
        english = json.loads(
            (_ROOT / "translations" / "en.json").read_text(encoding="utf-8")
        )

        found: list[tuple[str, str, str]] = []

        def walk(a, b, path=""):
            if isinstance(a, dict) and isinstance(b, dict):
                for key in a:
                    if key in b:
                        walk(a[key], b[key], f"{path}.{key}")
            elif isinstance(a, str) and isinstance(b, str) and a != b:
                found.append((path, a, b))

        walk(strings, english)
        return found

    def test_no_entity_name_disagrees(self):
        """Names are what a user sees, so a divergence here is visible
        in a way a description or a flow string is not."""
        offenders = [
            (p, a, b) for p, a, b in self._mismatches()
            if p.endswith(".name") and ".entity." in p
        ]

        assert not offenders, (
            "strings.json and translations/en.json give different names:\n"
            + "\n".join(f"  {p}\n    strings: {a}\n    en:      {b}"
                        for p, a, b in offenders)
        )


# ── formerly tests/test_guard_exception_translations.py ─────────────────────────
#
# Quality scale Gold, exception-translations: every message has the same
# placeholders in all eight languages, and Home Assistant can format it.
# That the code raises them so is in scripts/check_text_use.py and
# scripts/check_text_code_match.py.

PKG = pathlib.Path("custom_components/roomba_plus")


_LANGS = ["de", "en", "es", "fr", "it", "nl", "pl", "pt"]


def _messages(path: pathlib.Path) -> dict[str, str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {k: v["message"] for k, v in data.get("exceptions", {}).items()}


def _placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{(\w+)\}", text))


STRINGS = _messages(PKG / "strings.json")


@pytest.mark.parametrize("lang", _LANGS)
def test_every_translation_has_every_key_with_the_same_placeholders(lang):
    tr = _messages(PKG / "translations" / f"{lang}.json")
    assert set(tr) == set(STRINGS), sorted(set(STRINGS) ^ set(tr))
    wrong = [k for k in STRINGS if _placeholders(tr[k]) != _placeholders(STRINGS[k])]
    assert not wrong, wrong


def test_english_translation_equals_strings_json_entirely():
    """Home Assistant shows translations/en.json at runtime; strings.json
    is the source. They drifted twice in opposite directions: once the
    runtime text was newer, once the source was — English users missed a
    hint the flow actually supports."""
    src = json.loads((PKG / "strings.json").read_text(encoding="utf-8"))
    en = json.loads((PKG / "translations" / "en.json").read_text(encoding="utf-8"))
    assert en == src


@pytest.mark.parametrize("lang", _LANGS)
@pytest.mark.asyncio
async def test_home_assistant_can_format_every_message(hass, enable_custom_integrations, lang):
    """Through Home Assistant's own translation loader, not a copy of it."""
    from homeassistant.helpers.translation import async_get_translations

    from custom_components.roomba_plus.const import DOMAIN

    table = await async_get_translations(hass, lang, "exceptions", {DOMAIN})
    prefix = f"component.{DOMAIN}.exceptions."
    loaded = {k[len(prefix):-len(".message")]: v for k, v in table.items() if k.startswith(prefix)}
    assert set(loaded) == set(STRINGS)
    for key, text in loaded.items():
        filled = text.format(**{p: "X" for p in _placeholders(text)})
        assert "{" not in filled, (lang, key)


# ── the settings dialogs ──────────────────────────────────────────────


@pytest.mark.parametrize("lang", _LANGS)
def test_every_flow_field_has_a_description(lang):
    """26 fields had none: five in setup, 21 in the options."""
    data = json.loads((PKG / "translations" / f"{lang}.json").read_text(encoding="utf-8"))
    missing = []
    for area in ("config", "options"):
        for step, v in data.get(area, {}).get("step", {}).items():
            for field in v.get("data", {}):
                if field not in v.get("data_description", {}):
                    missing.append(f"{area}.{step}.{field}")
    assert not missing, missing


# ── the object id a new entity suggests ───────────────────────────────

@pytest.mark.parametrize(("module", "name"), [
    ("vacuum", "IRobotVacuum"), ("device_tracker", "RoombaDeviceTracker"),
])
def test_the_robot_itself_is_called_by_its_name_only(module, name):
    """No key behind the robot's name: `vacuum.robbie`, not
    `device_tracker.robbie_position`."""
    import importlib

    from tests.entities import built

    entity = built(getattr(importlib.import_module(f"custom_components.roomba_plus.{module}"), name))
    assert entity.unique_id
    assert entity.suggested_object_id is None


def test_base_suggested_object_id_strips_robot_prefix():
    """IRobotEntity.suggested_object_id returns the English key for prefixed uids."""
    from unittest.mock import MagicMock
    from custom_components.roomba_plus.entity import IRobotEntity

    obj = MagicMock(spec=IRobotEntity)
    obj.robot_unique_id = "roomba_plus_ABC123"
    obj._attr_unique_id = "roomba_plus_ABC123_battery_age_days"
    # Call the real property getter against the mock
    result = IRobotEntity.suggested_object_id.fget(obj)
    assert result == "battery_age_days"


def test_base_suggested_object_id_none_when_no_prefix_match():
    """Returns None when unique_id has no robot prefix (e.g. vacuum primary)."""
    from unittest.mock import MagicMock
    from custom_components.roomba_plus.entity import IRobotEntity

    obj = MagicMock(spec=IRobotEntity)
    obj.robot_unique_id = "roomba_plus_ABC123"
    obj._attr_unique_id = "roomba_plus_ABC123"  # exact match, no trailing key
    result = IRobotEntity.suggested_object_id.fget(obj)
    assert result is None


def test_base_suggested_object_id_handles_fav_id_with_underscores():
    """fav_id containing underscores is returned intact (prefix strip, not rfind)."""
    from unittest.mock import MagicMock
    from custom_components.roomba_plus.entity import IRobotEntity

    obj = MagicMock(spec=IRobotEntity)
    obj.robot_unique_id = "roomba_plus_ABC123"
    obj._attr_unique_id = "roomba_plus_ABC123_fav_my_fav_routine"
    result = IRobotEntity.suggested_object_id.fget(obj)
    # Must return the WHOLE suffix "fav_my_fav_routine", not just "routine"
    assert result == "fav_my_fav_routine"


class TestSelectorOptionKeysAreChecked:
    """4.3.6: the account picker's `__other__` and `__none__` failed
    hassfest on every run since 4.3.0b1, because the key check looked at
    `state` and `data` only and its failure report was unreachable."""

    @staticmethod
    def _module():
        from importlib import util
        import pathlib

        spec = util.spec_from_file_location(
            "ct", pathlib.Path("scripts/check_translations.py")
        )
        module = util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_a_bad_option_key_is_found(self):
        module = self._module()
        data = {"selector": {"known_account": {"options": {"__other__": "x", "ok_1": "y"}}}}

        assert module._check_key_syntax(data, ()) == [
            "selector.known_account.options.__other__: '__other__'"
        ]

    def test_a_bad_key_fails_the_report(self, monkeypatch, tmp_path, capsys):
        module = self._module()
        bad = tmp_path / "strings.json"
        bad.write_text('{"selector": {"a": {"options": {"__none__": "x"}}}}')
        monkeypatch.setattr(module, "STRINGS_PATH", bad)
        monkeypatch.setattr(module, "TRANSLATIONS_DIR", tmp_path / "none")

        assert module._report_key_syntax() == 1
        assert "__none__" in capsys.readouterr().out


@pytest.mark.parametrize("lang", _LANGS)
def test_no_html_tag_in_a_translation(lang):
    """The frontend formats every text with its message format, which takes
    `<a ...>` for a tag it cannot parse: the dialog shows "Translation
    error". A link with a target goes in a placeholder's value instead
    (care_guides.page_anchor) -- 18.10., the guide dialog's page link."""
    import json
    import re

    path = PKG / "translations" / f"{lang}.json"
    found: list[str] = []

    def walk(node, where):
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{where}.{key}")
        elif isinstance(node, str) and re.search(r"<[A-Za-z/]", node):
            found.append(where)

    walk(json.loads(path.read_text(encoding="utf-8")), lang)
    assert found == []


# ── Every action described once, in every language (4.6.0) ────────────
#
# The docs review for 4.6.0 found nine actions the action editor showed
# in English whatever the language, five actions with fields it showed
# untranslated, and seven reset actions it showed with no description at
# all: they were registered and not in services.yaml. services.yaml and
# strings.json also told two different stories about where clean_room's
# room names come from. One source now: services.yaml holds the fields and
# selectors, strings.json and the translations every name and text.


def _registered_actions() -> set[str]:
    from custom_components.roomba_plus import services

    hass = MagicMock()
    hass.services.has_service.return_value = False
    services.async_register_services(hass)
    return {call.args[1] for call in hass.services.async_register.call_args_list}


def _services_yaml() -> dict:
    import yaml

    return yaml.safe_load((PKG / "services.yaml").read_text(encoding="utf-8"))


def test_every_registered_action_is_in_services_yaml():
    missing = _registered_actions() - set(_services_yaml())
    assert not missing, f"registered but not described in services.yaml: {sorted(missing)}"


@pytest.mark.parametrize("lang", ["strings", "de", "en", "es", "fr", "it", "nl", "pl", "pt"])
def test_every_action_and_field_has_a_name_and_description(lang):
    path = PKG / "strings.json" if lang == "strings" else PKG / "translations" / f"{lang}.json"
    texts = json.loads(path.read_text(encoding="utf-8"))["services"]
    gaps = []
    for action, spec in _services_yaml().items():
        text = texts.get(action, {})
        if not text.get("name") or not text.get("description"):
            gaps.append(action)
        for field in (spec or {}).get("fields") or {}:
            entry = (text.get("fields") or {}).get(field, {})
            if not entry.get("name") or not entry.get("description"):
                gaps.append(f"{action}.{field}")
    assert not gaps, gaps


def test_services_yaml_carries_no_text_of_its_own():
    """A name or description here competes with the translation, and the
    two drifted apart (clean_room's room names)."""
    found = []
    for action, spec in _services_yaml().items():
        spec = spec or {}
        found += [f"{action}.{k}" for k in ("name", "description") if k in spec]
        for field, fspec in (spec.get("fields") or {}).items():
            found += [f"{action}.{field}.{k}" for k in ("name", "description") if k in (fspec or {})]
    assert not found, found


@pytest.mark.parametrize("lang", ["strings", "de", "en", "es", "fr", "it", "nl", "pl", "pt"])
def test_every_choice_in_an_action_is_translated(lang):
    """A choice list with fixed English labels showed in English in every
    language (cleaning mode, pad wetness, weekdays, frequency)."""
    path = PKG / "strings.json" if lang == "strings" else PKG / "translations" / f"{lang}.json"
    selectors = json.loads(path.read_text(encoding="utf-8")).get("selector", {})
    gaps = []
    for action, spec in _services_yaml().items():
        for field, fspec in ((spec or {}).get("fields") or {}).items():
            select = ((fspec or {}).get("selector") or {}).get("select")
            if not select or not select.get("options"):
                continue
            key = select.get("translation_key")
            options = (selectors.get(key) or {}).get("options", {}) if key else {}
            for option in select["options"]:
                value = option.get("value") if isinstance(option, dict) else option
                if isinstance(option, dict) or not options.get(str(value)):
                    gaps.append(f"{action}.{field}: {value}")
    assert not gaps, gaps


def test_the_glossary_words_are_used():
    """4.8-2: one word per thing. English as Home Assistant writes it
    (favorite, gray, canceled); in German the robot's base is the
    Station; Spanish and Portuguese call the mop pad mopa, Dutch the
    bin stofbak; a 900 series' learned areas are rooms, `area` being a
    Home Assistant area."""
    import json
    import re
    from pathlib import Path

    def values(lang):
        def walk(node):
            if isinstance(node, dict):
                for v in node.values():
                    yield from walk(v)
            elif isinstance(node, str):
                yield node
        path = Path("custom_components/roomba_plus") / (
            "strings.json" if lang == "strings" else f"translations/{lang}.json"
        )
        return list(walk(json.loads(path.read_text(encoding="utf-8"))))

    banned = {
        "strings": r"\b(favourites?|Favourites?|grey|Grey|cancelled|Cancelled|detected areas)\b",
        "en": r"\b(favourites?|Favourites?|grey|Grey|cancelled|Cancelled|detected areas)\b",
        "de": r"\bDock(?!ing)\w*\b|Dockingstation|Erkannte Bereiche",
        "es": r"\balmohadillas?\b",
        "pt": r"\balmofadas?\b",
        "nl": r"(?<!stof)\b[Bb]ak\b",
    }
    found = {
        lang: sorted({m.group(0) for v in values(lang) for m in re.finditer(pattern, v)})
        for lang, pattern in banned.items()
    }
    assert {lang: words for lang, words in found.items() if words} == {}


def test_the_suction_select_names_the_level_as_the_sensor_does():
    """4.8, Prime app 3.4.1: the select's levels 2, 3, 4 read as the
    sensor reads them (Medium, High, Maximum), in every language."""
    import json
    from pathlib import Path

    from custom_components.roomba_plus.select_prime import SUCTION_LEVELS

    for path in [Path("custom_components/roomba_plus/strings.json"),
                 *sorted(Path("custom_components/roomba_plus/translations").glob("*.json"))]:
        entity = json.loads(path.read_text(encoding="utf-8"))["entity"]
        sensor = entity["sensor"]["prime_suction_level"]["state"]
        select = entity["select"]["prime_suction_level"]["state"]
        by_level = {1: "low", 2: "medium", 3: "high", 4: "turbo"}
        for level, key in SUCTION_LEVELS.items():
            assert select[key] == sensor[by_level[level]], (path.name, key)


# ── The UX standard (CONTRIBUTING.md): what a check can count ───────────────

#: Notices that still show technical words. Only shrinks.
_TECHNICAL_ISSUES = {
    "smart_zones_need_naming",  # sends people to the diagnostics for zone ids
    "layout_change_detected",   # names the spot by its coordinates
}
_LANGS = ["strings", "de", "en", "es", "fr", "it", "nl", "pl", "pt"]


def _texts(lang: str) -> dict:
    import json
    from pathlib import Path

    name = "strings.json" if lang == "strings" else f"translations/{lang}.json"
    path = Path("custom_components/roomba_plus") / name
    return json.loads(path.read_text(encoding="utf-8"))


def test_field_help_has_at_most_30_words() -> None:
    """UX rule 2. One text had 125 words. Counted in English."""
    long = {
        f"{step}.{field}": len(text.split())
        for step, body in _texts("strings")["options"]["step"].items()
        for field, text in (body.get("data_description") or {}).items()
        if len(text.split()) > 30
    } | {
        f"{action}.{field}": len(text["description"].split())
        for action, body in _texts("strings")["services"].items()
        for field, text in body.get("fields", {}).items()
        if len(text["description"].split()) > 30
    }
    assert long == {}


def test_every_options_page_says_what_it_is_for() -> None:
    """UX rule 1. `settings` is the old combined form, no menu leads there."""
    without = {
        step for step, body in _texts("strings")["options"]["step"].items()
        if not body.get("description")
    }
    assert without <= {"settings"}


@pytest.mark.parametrize("lang", _LANGS)
def test_no_technical_words_in_notices(lang: str) -> None:
    """UX rule 7: field names and protocols belong in the diagnostics."""
    import json
    import re

    words = re.compile(r"bbrun|SMBus|MQTT|baseline|region_ids|_mm\}|\{last_phase\}|\{cause\}", re.I)
    found = {
        key for key, body in _texts(lang)["issues"].items()
        # The cause of an error notice is a sentence, not a state.
        if key != "maintenance_error_care" and words.search(json.dumps(body))
    }
    assert found <= _TECHNICAL_ISSUES
