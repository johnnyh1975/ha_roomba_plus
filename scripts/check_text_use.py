#!/usr/bin/env python3
"""The texts and icons and the code that uses them fit together (#352).

check_translations.py compares the languages with each other, and
check_text_code_match.py the wording of errors and notices with what the
code passes. This looks at the use, in both directions:

- ERRORS. Every Home Assistant exception raised has a text of ours, takes
  no value the text does not use, and no error text is left over. A
  `vol.Invalid` is for schemas; from an action it reaches people in
  English.
- ENTITIES. Every entity's translation key has a name and an icon, and no
  name and no icon has outlived its entity.
- NAMES. A class with a translation key sets no fixed name, which would
  win over the translation, and gives Home Assistant an English object
  id, or the entity id would follow the language of the installation.
- FORMS. A step's dialog passes every value its title and description
  use: a missing one shows as "Translation [formatjs Error ...]" in place
  of the instructions (4.2.18).
- CHOICES. A selector's labels come from strings.json and cover its
  options, and every entry of a menu has a label.

What is true of strings.json is true of the eight languages:
check_translations.py holds their keys equal.
"""
from __future__ import annotations

import ast
import json
import sys
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_text_code_match import ERROR_HELPER, placeholders

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "custom_components" / "roomba_plus"

Modules = dict[str, ast.Module]

HA_EXCEPTIONS = {
    "HomeAssistantError", "ServiceValidationError", "ConfigEntryNotReady",
    "ConfigEntryAuthFailed", "ConfigEntryError", "UpdateFailed", "IntegrationError",
}

#: An error whose key is chosen by `cloud_errors.translation_key()` can
#: have any key that starts so: one per reason of roombapy-prime.
CHOSEN_AT_RUNTIME = {"cloud_errors.translation_key": "cloud_"}

#: A platform's modules: `sensor.py` and every `sensor_*.py`.
PLATFORMS = (
    "binary_sensor", "device_tracker", "sensor", "button", "select", "switch", "image",
    "vacuum", "calendar", "todo", "number", "event", "update",
)

#: Modules with a platform's entities under another name.
ENTITIES_ELSEWHERE = {"prime_schedule_switch.py": "switch", "obstacle_review.py": "sensor"}

#: Shows Home Assistant's own icon for an event.
HOME_ASSISTANTS_ICON = {"mission_result"}

#: Entities that choose their icon in code, which wins over icons.json.
ICON_IN_CODE = {
    "prime_quiet_hours", "prime_quiet_hours_active", "prime_cleaning_mode", "prime_map",
}

#: Keys put together at run time, so no literal names them.
KEY_AT_RUNTIME = {
    "prime_empty_bin", "prime_wash_pad", "prime_stop_pad_dry",
    "prime_start_pad_dry", "favorite",
    # One per kind of area (sensor_areas.py) and per Prime stream
    # (sensor_prime.PrimeStreamSeenSensor).
    "area_last_vacuumed", "area_last_mopped",
    "prime_stream_shadows", "prime_stream_timeline",
    "prime_stream_live_map", "prime_stream_rejections",
    # A Prime part's done button (button_prime._PART_DONE_KEYS).
    "part_done_battery", "part_done_cliff_sensors", "part_done_dirt_bag",
    "part_done_dock_washing_system", "part_done_edge_brush", "part_done_filter",
    "part_done_mop_pads", "part_done_mop_washing_system",
    "part_done_multi_surface_brush", "part_done_pad_wash_cleaning",
    "part_done_pad_wash_replacement",
    # A refusal while the dock works (vacuum.IRobotVacuum._DOCK_BUSY).
    "dock_emptying_bin", "dock_refilling_tank", "dock_washing_pad", "dock_drying_pad",
}

#: Icons kept for entities no longer made (v3.0) that an installation can
#: still have registered.
ICON_OF_A_FORMER_ENTITY = {
    "recent_completion_rate", "recent_cleaning_speed", "recent_coverage_pct",
    "cleaning_speed_trend", "recent_dirt_density", "recent_recharge_fraction",
    "recent_recharges", "recent_evacuations", "recent_dirt_events",
    "recent_error_code", "recent_error_time",
    "recent_wifi_floor", "recent_wifi_stability",
}

#: Takes its name from the app: the user's own words.
NAMED_BY_THE_USER = {"FavoriteButton"}


def _name(node: ast.AST) -> str:
    return getattr(node, "attr", None) or getattr(node, "id", "")


def _keywords(call: ast.Call) -> dict[str | None, ast.expr]:
    return {k.arg: k.value for k in call.keywords}


def _calls(modules: Mapping[str, ast.AST]) -> Iterator[tuple[str, ast.Call, str]]:
    for module, tree in modules.items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                yield f"{module}:{node.lineno}", node, _name(node.func)


def _needed(text: Any) -> set[str]:
    if isinstance(text, str):
        return placeholders(text)
    return set().union(*map(_needed, text.values())) if isinstance(text, dict) else set()


# -- errors -----------------------------------------------------------------


def errors_have_a_text(modules: Modules) -> list[str]:
    found = []
    for module, tree in modules.items():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Raise) or not isinstance(node.exc, ast.Call):
                continue
            where, name, given = f"{module}:{node.lineno}", _name(node.exc.func), _keywords(node.exc)
            if name == "Invalid":
                found.append(f"{where}: vol.Invalid is raised outside a schema; its text is English only")
            elif name in HA_EXCEPTIONS:
                if "translation_key" not in given:
                    found.append(f"{where}: {name} without a translation_key")
                if _name(given.get("translation_domain", node)) != "DOMAIN":
                    found.append(f"{where}: {name} needs translation_domain=DOMAIN")
                key, values = given.get("translation_key"), given.get("translation_placeholders")
                if isinstance(key, ast.Call) and ast.unparse(key.func) in CHOSEN_AT_RUNTIME and (
                    values is None or ast.unparse(values) != ast.unparse(key).replace(
                        ".translation_key(", ".translation_placeholders(")
                ):
                    found.append(f"{where}: the values are not those of the chosen text")
    return found


def error_texts_are_used(modules: Modules, exceptions: dict[str, Any]) -> list[str]:
    found, used, prefixes = [], set(), set()
    for where, call, name in _calls(modules):
        given = _keywords(call)
        if name == ERROR_HELPER and call.args and isinstance(call.args[0], ast.Constant):
            key_used = str(call.args[0].value)
            used.add(key_used)
            if key_used in exceptions and (spare := set(filter(None, given)) - _needed(exceptions[key_used])):
                found.append(f"{where}: {key_used} does not use {sorted(spare)}")
            continue
        if name not in HA_EXCEPTIONS or "translation_key" not in given:
            continue
        key, passed = given["translation_key"], given.get("translation_placeholders")
        if isinstance(key, ast.Call):
            prefixes.add(CHOSEN_AT_RUNTIME.get(ast.unparse(key.func), "\0"))
        for part in ast.walk(key):
            if not isinstance(part, ast.Constant) or not isinstance(part.value, str):
                continue
            used.add(part.value)
            if part is key and part.value in exceptions and isinstance(passed, ast.Dict):
                names = {k.value for k in passed.keys if isinstance(k, ast.Constant)}
                if spare := names - _needed(exceptions[part.value]):
                    found.append(f"{where}: {part.value} does not use {sorted(spare)}")
    found += [
        f"strings.json: exceptions.{key} is raised nowhere"
        for key in sorted(set(exceptions) - used - KEY_AT_RUNTIME) if not key.startswith(tuple(prefixes) or "\0")
    ]
    return found


# -- entities ---------------------------------------------------------------


def platform_of(module: str) -> str | None:
    if module in ENTITIES_ELSEWHERE:
        return ENTITIES_ELSEWHERE[module]
    stem = module.removesuffix(".py")
    return next((p for p in PLATFORMS if stem == p or stem.startswith(f"{p}_")), None)


def entity_keys(tree: ast.Module) -> Iterator[tuple[int, str]]:
    """(line, key) of each translation key an entity or description takes."""
    for node in ast.walk(tree):
        value: ast.expr | None = None
        if isinstance(node, ast.Call):
            given = _keywords(node)
            # An error's or a notice's key is no entity's.
            if "translation_domain" not in given and _name(node.func) not in (
                "async_create_issue", "SelectSelectorConfig", *HA_EXCEPTIONS
            ):
                value = given.get("translation_key")
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(_name(t) == "_attr_translation_key" for t in targets):
                value = node.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            yield node.lineno, value.value


def entities_have_name_and_icon(
    modules: Modules, names: dict[str, Any], icons: dict[str, Any]
) -> list[str]:
    found = []
    for module, tree in modules.items():
        if (platform := platform_of(module)) is None:
            continue
        for line, key in entity_keys(tree):
            if key not in names.get(platform, {}):
                found.append(f"{module}:{line}: no name entity.{platform}.{key} in strings.json")
            if key not in icons.get(platform, {}) and key not in ICON_IN_CODE | HOME_ASSISTANTS_ICON:
                found.append(f"{module}:{line}: no icon entity.{platform}.{key} in icons.json")
    return found


def _written(modules: Modules) -> set[str]:
    """Every text in the code, and the fixed parts of the built ones.
    migrations.py is left out: it holds the former names on purpose."""
    return {
        node.value
        for module, tree in modules.items() if module != "migrations.py"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


def no_name_or_icon_left_over(
    modules: Modules, names: dict[str, Any], icons: dict[str, Any]
) -> list[str]:
    written = _written(modules)
    parts = {text for text in written if len(text) >= 6 and "_" in text}
    found = [
        f"strings.json: entity.{platform}.{key} names no entity"
        for platform, keys in names.items() for key in keys
        if key not in written and not any(part in key for part in parts)
    ]
    used: dict[str, set[str]] = {}
    for module, tree in modules.items():
        if platform := platform_of(module):
            used.setdefault(platform, set()).update(key for _, key in entity_keys(tree))
    found += [
        f"icons.json: entity.{platform}.{key} belongs to no entity"
        for platform, keys in icons.items()
        for key in sorted(set(keys) - used.get(platform, set())
                          - KEY_AT_RUNTIME - ICON_OF_A_FORMER_ENTITY)
    ]
    return found


# -- names and object ids ---------------------------------------------------


def names_follow_the_language(modules: Modules) -> list[str]:
    classes = {
        node.name: (module, node)
        for module, tree in modules.items() for node in tree.body
        if isinstance(node, ast.ClassDef)
    }

    def has_object_id(name: str) -> bool:
        if name not in classes:
            return False
        node = classes[name][1]
        return any(isinstance(n, ast.FunctionDef) and n.name == "suggested_object_id" for n in node.body) or (
            any(has_object_id(_name(base)) for base in node.bases))

    found = []
    for name, (module, node) in classes.items():
        fixed = {
            _name(target): part.value
            for part in ast.walk(node) if isinstance(part, (ast.Assign, ast.AnnAssign))
            for target in (part.targets if isinstance(part, ast.Assign) else [part.target])
            if isinstance(part.value, ast.Constant) and isinstance(part.value.value, str)
        }
        if "_attr_translation_key" not in fixed:
            continue
        if "_attr_name" in fixed and name not in NAMED_BY_THE_USER:
            found.append(f"{module}:{node.lineno} {name}: _attr_name wins over the translation")
        if not has_object_id(name):
            found.append(f"{module}:{node.lineno} {name}: no suggested_object_id, "
                         "the entity id would follow the language")
    return found


# -- forms ------------------------------------------------------------------


def forms_pass_what_their_text_uses(modules: Modules, texts: dict[str, Any]) -> list[str]:
    """Only values given as a literal dict with literal names can be
    followed here."""
    found = []
    for module, tree in modules.items():
        for owner in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            bases = " ".join(ast.unparse(base) for base in owner.bases)
            section = "options" if "OptionsFlow" in bases else "config" if "ConfigFlow" in bases else None
            if section is None:
                continue
            for where, call, name in _calls({module: owner}):
                given = _keywords(call)
                step, passed = given.get("step_id"), given.get("description_placeholders", ast.Dict([], []))
                if name != "async_show_form" or not isinstance(step, ast.Constant) or not isinstance(passed, ast.Dict):
                    continue
                keys = [k.value if isinstance(k, ast.Constant) else None for k in passed.keys]
                text = texts.get(section, {}).get("step", {}).get(step.value, {})
                needed = _needed({k: v for k, v in text.items() if k in ("title", "description")})
                if None not in keys and (missing := needed - set(map(str, keys))):
                    found.append(f"{where}: the text of {section}.{step.value} uses {sorted(missing)}")
    return found


# -- choices ----------------------------------------------------------------


def choices_have_labels(modules: Modules, selectors: dict[str, Any]) -> list[str]:
    found = []
    for where, call, name in _calls(modules):
        given = _keywords(call)
        if name == "SelectOptionDict" and isinstance(given.get("label"), ast.Constant):
            found.append(f"{where}: a fixed label is the same in every language")
        key, options = given.get("translation_key"), given.get("options")
        if name == "SelectSelectorConfig" and isinstance(key, ast.Constant) and isinstance(options, ast.List):
            offered = {o.value for o in options.elts if isinstance(o, ast.Constant)}
            if missing := offered - set(selectors.get(str(key.value), {}).get("options", {})):
                found.append(f"{where}: selector.{key.value} has no label for {sorted(missing)}")
    return found


def menus_have_labels(modules: Modules, steps: dict[str, Any]) -> list[str]:
    """`menu.append("rooms")`: an entry without a label shows its key."""
    named = {option for step in steps.values() for option in step.get("menu_options", {})}
    return [
        f"{where}: the menu entry {call.args[0].value} has no label"
        for where, call, name in _calls(modules)
        if name == "append" and isinstance(call.func, ast.Attribute) and _name(call.func.value) == "menu"
        and call.args and isinstance(call.args[0], ast.Constant) and call.args[0].value not in named
    ]


def problems(modules: Modules, texts: dict[str, Any], icons: dict[str, Any]) -> list[str]:
    names = texts.get("entity", {})
    return [
        *errors_have_a_text(modules),
        *error_texts_are_used(modules, texts.get("exceptions", {})),
        *entities_have_name_and_icon(modules, names, icons),
        *no_name_or_icon_left_over(modules, names, icons),
        *names_follow_the_language(modules),
        *forms_pass_what_their_text_uses(modules, texts),
        *choices_have_labels(modules, texts.get("selector", {})),
        *menus_have_labels(modules, texts.get("options", {}).get("step", {})),
    ]


def main() -> int:
    found = problems(
        {p.name: ast.parse(p.read_text(encoding="utf-8")) for p in sorted(PACKAGE.glob("*.py"))},
        json.loads((PACKAGE / "strings.json").read_text(encoding="utf-8")),
        json.loads((PACKAGE / "icons.json").read_text(encoding="utf-8")).get("entity", {}),
    )
    if found:
        print(f"::error::{len(found)} place(s) where texts, icons and code do not fit:")
        for line in found:
            print(f"    {line}")
        return 1
    print("OK: every text and icon has its use, and every use its text and icon.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
