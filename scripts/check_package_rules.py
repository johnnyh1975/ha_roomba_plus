#!/usr/bin/env python3
"""Rules about the whole package that no single test can hold (#352).

Each rule was written after a fault of its own shape. They read the
source because they are about how it is written, in every module: a test
runs one case, and the next module that makes the same mistake has none.
Until 4.9.4 they stood in the test suite, some of them twice.

A rule is a function that takes the modules and returns its findings,
one line each. `tests/test_guards_can_fail.py` shows each of them a
fault it must find and the correct form it must leave alone.
"""
from __future__ import annotations

import ast
import collections
import functools
import gc
import hashlib
import re
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import cast

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_text_use import PLATFORMS

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "custom_components" / "roomba_plus"
TESTS = ROOT / "tests"

Modules = dict[str, ast.Module]
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


@functools.cache
def _by_type(tree: ast.Module) -> dict[type[ast.AST], list[ast.AST]]:
    """The nodes of a module by their type: each rule asks for a few of
    the two million of the package and its tests."""
    found: dict[type[ast.AST], list[ast.AST]] = collections.defaultdict(list)
    for node in ast.walk(tree):
        found[type(node)].append(node)
    return found


def _nodes[N: ast.AST](modules: Modules, *types: type[N]) -> Iterator[tuple[str, N]]:
    for name, tree in modules.items():
        for kind in types:
            for node in _by_type(tree).get(kind, ()):
                yield name, cast(N, node)


def _called(node: ast.AST) -> str:
    """The name of the function a call calls, or ""."""
    if not isinstance(node, ast.Call):
        return ""
    return getattr(node.func, "attr", None) or getattr(node.func, "id", "")


# -- private attributes of the stores ---------------------------------------

#: Private name: (its module, what to use instead).
STORE_PRIVATES: dict[str, tuple[str, str]] = {
    "_records": ("mission_store.py", "MissionStore.records / append_validated()"),
    "_record_ids": ("mission_store.py", "MissionStore.append_validated()"),
    "_extract_rid": ("mission_store.py", "MissionStore.extract_rid()"),
    "_stuck": ("grid_store.py", "GridStore.stuck_count() / stuck_pattern()"),
    "_furniture_dismissed_at": (
        "grid_store.py",
        "GridStore.furniture_dismissed_cells() / is_furniture_dismissed()",
    ),
    "_schedule_save": ("mission_timer_store.py", "MissionTimerStore.schedule_save()"),
    "_last_phase_ts": ("mission_timer_store.py", "MissionTimerStore.last_phase_ts"),
}


def store_privates(modules: Modules) -> list[str]:
    """A store's private attributes are used in its own module only."""
    found = []
    for name, node in _nodes(modules, ast.Attribute):
        if node.attr not in STORE_PRIVATES:
            continue
        # `self._stuck` elsewhere is that class's own attribute.
        of_self = isinstance(node.value, ast.Name) and node.value.id == "self"
        owner, instead = STORE_PRIVATES[node.attr]
        if name != owner and not of_self:
            found.append(f"{name}:{node.lineno}: .{node.attr}; use {instead}")
    return found


# -- record_success / record_failure ----------------------------------------


def _sites(modules: Modules, function: str) -> dict[str, set[str]]:
    """{site name: the modules that record it}."""
    sites: dict[str, set[str]] = collections.defaultdict(set)
    for name, node in _nodes(modules, ast.Call):
        if (
            _called(node) == function
            and node.args and isinstance(node.args[0], ast.Constant)
        ):
            sites[str(node.args[0].value)].add(name)
    return sites


def success_after_the_risk(modules: Modules) -> list[str]:
    """In a `try` that awaits, `record_success` comes after the await: on
    an earlier line it has fired when the await fails."""
    found = []
    for name, node in _nodes(modules, ast.Try):
        inside = [part for statement in node.body for part in ast.walk(statement)]
        awaits = [part.lineno for part in inside if isinstance(part, ast.Await)]
        found += [
            f"{name}:{part.lineno}: record_success before the await that can fail"
            for part in inside
            if isinstance(part, ast.Call) and _called(part) == "record_success"
            and awaits and part.lineno < min(awaits)
        ]
    return found


def both_outcomes_recorded(modules: Modules) -> list[str]:
    """A site that records only failures reports a healthy path as broken
    after two slow calls; one that records only successes reports nothing.
    A name used in two modules lets one path's success hide the other's
    failure."""
    good, bad = _sites(modules, "record_success"), _sites(modules, "record_failure")
    found = [f"site {s!r} records a failure and never a success" for s in sorted(set(bad) - set(good))]
    found += [f"site {s!r} records a success and never a failure" for s in sorted(set(good) - set(bad))]
    for site in sorted(set(good) | set(bad)):
        where = good.get(site, set()) | bad.get(site, set())
        if len(where) > 1:
            found.append(f"site {site!r} is used in several modules: {sorted(where)}")
    return found


# -- values that are not what they look like --------------------------------


def timestamps_catch_overflow(modules: Modules) -> list[str]:
    """`datetime.fromtimestamp` raises OverflowError for a value beyond
    the platform's time_t, as a corrupt timestamp from the robot is."""
    found = []
    for name, node in _nodes(modules, ast.Try):
        if not any(
            _called(part) in {"fromtimestamp", "utc_from_timestamp"}
            for statement in node.body for part in ast.walk(statement)
        ):
            continue
        for handler in node.handlers:
            caught = ast.unparse(handler.type) if handler.type else "BaseException"
            if "Exception" not in caught and "OverflowError" not in caught:
                found.append(f"{name}:{handler.lineno}: except {caught} lets OverflowError through")
    return found


def empty_text_is_not_none(modules: Modules) -> list[str]:
    """A variable set to "" is not tested with `is None`. The migration to
    schema 21 did so three times, renamed every entity to "" and stopped."""
    found = []
    for name, function in _nodes(modules, *_FUNCTIONS):
        empty: set[str] = set()
        for node in ast.walk(function):
            if (
                isinstance(node, (ast.Assign, ast.AnnAssign))
                and isinstance(node.value, ast.Constant) and node.value.value == ""
            ):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                empty |= {t.id for t in targets if isinstance(t, ast.Name)}
        found += [
            f"{name}:{node.lineno} {function.name}: '{node.left.id}' is set to \"\" "
            "but tested with `is None`"
            for node in ast.walk(function)
            if isinstance(node, ast.Compare)
            and isinstance(node.left, ast.Name) and node.left.id in empty
            and any(isinstance(op, (ast.Is, ast.IsNot)) for op in node.ops)
            and any(isinstance(c, ast.Constant) and c.value is None for c in node.comparators)
        ]
    return found


def warnings_name_their_cause(modules: Modules) -> list[str]:
    """A broad except that warns says what failed. The startup cloud fetch
    did not: a rate limit, a DNS failure and a rejected password all
    produced one sentence (@ScenicSystemsLLC)."""
    found = []
    for name, node in _nodes(modules, ast.ExceptHandler):
        if node.name is not None:
            continue
        if node.type is not None and ast.unparse(node.type) != "Exception":
            continue
        body = ast.unparse(node)
        if ("_LOGGER.warning" in body or "_LOGGER.error" in body) and "exc_info" not in body:
            found.append(f"{name}:{node.lineno}: warns without naming the error")
    return found


# -- one definition ---------------------------------------------------------

#: Helpers that once existed several times and drifted: module, names.
DEFINED_ONCE: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("const.py", ("room_slug", "_slug", "_room_slug")),
    ("geometry_utils.py", ("point_in_polygon", "_point_in_polygon", "_point_in_polygon_grid")),
)

#: Methods Home Assistant asks for look alike across entities.
ALIKE_IS_FINE = {"async_added_to_hass", "__init__", "available", "native_value"}

#: Shorter functions that look alike are no finding.
LONG_ENOUGH = 12


def defined_once(modules: Modules) -> list[str]:
    """The room slug and the polygon test have one definition each."""
    found = []
    for home, names in DEFINED_ONCE:
        found += [
            f"{name}:{node.lineno}: {node.name} is defined in {home}"
            for name, node in _nodes(modules, *_FUNCTIONS)
            if node.name in names and name != home
        ]
    return found


def no_copied_functions(modules: Modules) -> list[str]:
    """No two longer functions have the same body."""
    alike: dict[str, list[str]] = collections.defaultdict(list)
    for name, node in _nodes(modules, *_FUNCTIONS):
        if (
            node.name in ALIKE_IS_FINE
            or (node.end_lineno or 0) - node.lineno < LONG_ENOUGH
        ):
            continue
        body = "".join(
            ast.dump(s, annotate_fields=False) for s in node.body
            if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
        )
        alike[hashlib.sha256(body.encode()).hexdigest()].append(f"{name}:{node.lineno} {node.name}")
    return ["the same body: " + ", ".join(places) for places in alike.values() if len(places) > 1]


# -- what Home Assistant schedules runs on the event loop -------------------

#: Scheduler: position of the callable among the positional arguments.
SCHEDULERS = {
    "async_track_time_interval": 1,
    "async_call_later": 2,
    "async_track_time_change": 1,
    "async_track_utc_time_change": 1,
    "async_track_point_in_time": 1,
    "async_track_point_in_utc_time": 1,
    "async_track_state_change_event": 2,
    "async_dispatcher_connect": 2,
    "async_listen": 1,
    "async_listen_once": 1,
}

#: Targets that cannot be followed here: the test that checks them.
FOLLOWED_AT_RUNTIME = {
    "_mission_cb.recheck_stuck_end_state": "test_the_stuck_end_recheck_runs_on_the_loop",
}


def _on_the_loop(function: ast.AST) -> bool:
    return isinstance(function, ast.AsyncFunctionDef) or (
        isinstance(function, ast.FunctionDef) and any(
            ast.unparse(d).rsplit(".", 1)[-1] == "callback" for d in function.decorator_list
        )
    )


def _off_the_loop(target: ast.expr, defined: dict[str, list[ast.AST]]) -> str | None:
    """What is wrong with a scheduler's target, or None."""
    if isinstance(target, ast.Call) and ast.unparse(target.func) == "callback":
        return None
    if isinstance(target, ast.Lambda):
        return "a lambda runs in the thread pool"
    text = ast.unparse(target)
    if isinstance(target, ast.Name) or text == f"self.{getattr(target, 'attr', '')}":
        called = text.removeprefix("self.")
        functions = defined.get(called)
        if functions:
            return None if all(map(_on_the_loop, functions)) else (
                f"{called} is neither async nor @callback")
        # Home Assistant's own, such as async_write_ha_state.
        return None if called.startswith("async_") else f"{called} cannot be followed"
    return None if text in FOLLOWED_AT_RUNTIME else f"{text} cannot be followed"


def scheduled_on_the_loop(modules: Modules) -> list[str]:
    """Home Assistant runs a plain function it schedules in a thread. The
    recheck of a stuck end was one, and its mission was never recorded:
    `entry.async_create_task` raises there (4.2.13)."""
    found = []
    for name, tree in modules.items():
        defined: dict[str, list[ast.AST]] = collections.defaultdict(list)
        for _, function in _nodes({name: tree}, *_FUNCTIONS):
            defined[function.name].append(function)
        for _, node in _nodes({name: tree}, ast.Call):
            position = SCHEDULERS.get(_called(node))
            if position is None or len(node.args) <= position:
                continue
            if problem := _off_the_loop(node.args[position], defined):
                found.append(f"{name}:{node.lineno} {_called(node)}: {problem}")
    return found


# -- the runtime data -------------------------------------------------------

#: What a mock answers itself.
OF_A_MOCK = {"return_value", "side_effect", "spec", "reset_mock"}

#: One state machine, its rules kept in async_check_battery_contact_issue().
BATTERY_CONTACT = {
    "last_batpct_value", "last_batpct_at", "consecutive_battery_contact_anomaly",
    "current_charge_cycle_peak", "charge_cycle_peaks", "was_charging",
}


def _of_runtime_data(modules: Modules, *, fields: bool = False) -> set[str]:
    """The names RoombaData has, or only its fields."""
    # The tests are read without the package beside them.
    models = modules.get("models.py") or ast.parse(
        (PACKAGE / "models.py").read_text(encoding="utf-8"))
    return {
        node.target.id if isinstance(node, ast.AnnAssign) else node.name
        for data in _by_type(models)[ast.ClassDef]
        if isinstance(data, ast.ClassDef) and data.name == "RoombaData"
        for node in data.body
        if (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name))
        or (isinstance(node, _FUNCTIONS) and not fields)
    }


def _runtime_names(modules: Modules, context: type[ast.expr_context]) -> Iterator[tuple[str, str]]:
    """(place, name) of each `runtime_data.<name>`."""
    for name, node in _nodes(modules, ast.Attribute):
        owner = getattr(node.value, "attr", None) or getattr(node.value, "id", None)
        if (
            owner == "runtime_data" and isinstance(node.ctx, context)
            and node.attr not in OF_A_MOCK and not node.attr.startswith("assert_")
        ):
            yield f"{name}:{node.lineno}", node.attr


def runtime_data_has_the_name(modules: Modules) -> list[str]:
    """What is read from or set on `runtime_data` is a field of RoombaData.
    image_prime.py read `prime_live_bundle`, which nothing sets."""
    known = _of_runtime_data(modules)
    return [f"{where}: RoombaData has no {name}"
            for where, name in _runtime_names(modules, ast.expr_context) if name not in known]


def tests_set_what_exists(modules: Modules) -> list[str]:
    """A test sets only what RoombaData has: a mock takes any name, and
    eighteen tests set one that had been removed."""
    known = _of_runtime_data(modules)
    return [f"{where}: RoombaData has no {name}"
            for where, name in _runtime_names(modules, ast.Store) if name not in known]


def runtime_data_is_used(modules: Modules) -> list[str]:
    """No field of RoombaData outlives its use. Two were computed at every
    cloud update for a consumer that had been gone for two versions."""
    others = {name: tree for name, tree in modules.items() if name != "models.py"}
    used = {node.attr for _, node in _nodes(others, ast.Attribute)}
    used |= {str(node.arg) for _, node in _nodes(others, ast.keyword)}
    used |= {node.value for _, node in _nodes(others, ast.Constant) if isinstance(node.value, str)}
    return [f"models.py: RoombaData.{name} is used nowhere else"
            for name in sorted(_of_runtime_data(modules, fields=True) - used)]


def battery_contact_in_one_place(modules: Modules) -> list[str]:
    """The six fields of the battery contact check are written in
    repairs.py only: a second writer breaks the rules between them."""
    found = []
    for name, node in _nodes(modules, ast.Attribute, ast.Call):
        if isinstance(node, ast.Call):
            target = node.func.value if _called(node) in {"append", "clear"} and (
                isinstance(node.func, ast.Attribute)) else None
        else:
            target = node if isinstance(node.ctx, ast.Store) else None
        if (
            isinstance(target, ast.Attribute) and target.attr in BATTERY_CONTACT
            and name not in {"repairs.py", "models.py"}
        ):
            found.append(f"{name}:{node.lineno}: .{target.attr} is written in repairs.py only")
    return found


# -- one place for a meaning ------------------------------------------------

#: The labels Home Assistant shows, not the robot's phases.
SETS_OF_LABELS = {"device_trigger.py"}


def phases_in_const(modules: Modules) -> list[str]:
    """A set of phases is defined in const.py, under a name that says which
    question it answers. `_ON_DOCK_PHASES` was {charge, evac} in one module
    and {charge} in another; and only const.py says why `evac` counts as
    cleaning."""
    found = []
    for name, node in _nodes(modules, ast.Assign, ast.AnnAssign, ast.Set):
        if name in {"const.py"} | SETS_OF_LABELS:
            continue
        if isinstance(node, ast.Set):
            inside = {part.value for part in node.elts if isinstance(part, ast.Constant)}
            if inside == {"run", "hmMidMsn", "evac"}:
                found.append(f"{name}:{node.lineno}: that is CLEANING_PHASES in const.py")
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        if isinstance(node.value, (ast.Set, ast.Call, ast.BinOp)) and any(
            str(getattr(t, "id", None) or getattr(t, "attr", "")).endswith("_PHASES") for t in targets
        ):
            found.append(f"{name}:{node.lineno}: a set of phases of its own")
    return found


def hours_through_the_helper(modules: Modules) -> list[str]:
    """The hours of `bbrun` are read by lifetime_hours() in const.py: a
    j-series robot counts elsewhere, and maintenance read 0 there while
    the sensor was right."""
    found = []
    for name, node in _nodes(modules, ast.Call, ast.Subscript):
        if isinstance(node, ast.Call):
            read = _called(node) == "get" and node.args and isinstance(node.func, ast.Attribute)
            key, owner = (node.args[0], node.func.value) if read else (None, None)  # type: ignore[attr-defined]
        else:
            key, owner = node.slice, node.value
        if (
            name != "const.py" and isinstance(key, ast.Constant) and key.value == "hr"
            and owner is not None and re.search(r"'bbrun'|_bbrun$", ast.unparse(owner))
        ):
            found.append(f"{name}:{node.lineno}: use lifetime_hours()")
    return found


#: Set up for Prime when their option is on (`_optional_platforms()`).
WITH_AN_OPTION = {"calendar", "todo"}


def prime_platforms_are_listed(modules: Modules) -> list[str]:
    """A platform with a branch for Prime is in PRIME_PLATFORMS, or Home
    Assistant never sets it up: binary_sensor.py and switch.py had one,
    tested, that no Prime robot ever reached."""
    listed = {
        node.attr.lower()
        for _, assign in _nodes({"const.py": modules.get("const.py", ast.Module([], []))}, ast.AnnAssign)
        if getattr(assign.target, "id", "") == "PRIME_PLATFORMS"
        for node in ast.walk(assign) if isinstance(node, ast.Attribute)
    }
    with_a_branch = {
        name.removesuffix(".py")
        for name, node in _nodes(modules, ast.Attribute) if node.attr == "CLOUD_ONLY"
    }
    return [f"{name}.py: has a branch for Prime and is not in PRIME_PLATFORMS"
            for name in sorted(with_a_branch & set(PLATFORMS) - listed - WITH_AN_OPTION)]


def prime_ids_in_prime_classes(modules: Modules) -> list[str]:
    """Only a Prime class gives a unique id with `_prime_` in it: when a
    robot moves to the local connection, the entities with one go."""
    found = []
    for name, owner in _nodes(modules, ast.ClassDef):
        found += [
            f"{name}:{node.lineno} {owner.name}: a unique id with `_prime_`"
            for node in ast.walk(owner)
            if isinstance(node, ast.Assign) and "Prime" not in owner.name
            and any(getattr(t, "attr", getattr(t, "id", "")) == "_attr_unique_id" for t in node.targets)
            and "_prime_" in ast.unparse(node.value)
        ]
    return found


# -- one way to do it -------------------------------------------------------


def an_entry_has_no_hass(modules: Modules) -> list[str]:
    """A config entry has no `hass`. Read with `getattr` it was None in
    three places, one of them the signal that creates the room sensors
    (@mrsnyds)."""
    found = []
    for name, node in _nodes(modules, ast.Attribute, ast.Call):
        if isinstance(node, ast.Attribute):
            owner, read = node.value, node.attr
        elif _called(node) == "getattr" and len(node.args) > 1 and isinstance(node.args[1], ast.Constant):
            owner, read = node.args[0], str(node.args[1].value)
        else:
            continue
        if read == "hass" and re.search(r"(^|[._])entry$", ast.unparse(owner)):
            found.append(f"{name}:{node.lineno}: a config entry has no hass")
    return found


def no_whole_record_in_the_log(modules: Modules) -> list[str]:
    """No log call is given what the cloud says about an account or a
    robot: the record holds the robot's password, and one reached the log."""
    whole = re.compile(r"robots(\.values\(\).*)?|.*\brobots\.values\(\).*|(.*\.)?login_result(\.raw)?")
    return [
        f"{name}:{node.lineno}: {ast.unparse(value)} holds passwords"
        for name, node in _nodes(modules, ast.Call)
        if isinstance(node.func, ast.Attribute) and ast.unparse(node.func.value) == "_LOGGER"
        for value in node.args[1:] if whole.fullmatch(ast.unparse(value))
    ]


#: What has one way to be done: its name, where it is allowed, instead of it.
IN_ONE_PLACE: dict[str, tuple[set[str], str]] = {
    # Rooms were cleaned on the version of the map before the user's edits.
    "resolve_user_pmapv_id": ({"room_cleaning.py", "diagnostics.py"}, "refresh_command_version()"),
    "_resolve_pmapv_id": ({"room_cleaning.py"}, "refresh_command_version()"),
    "active_user_pmapv_id": ({"cloud_coordinator.py"}, "refresh_command_version()"),
}


def in_one_place(modules: Modules) -> list[str]:
    """Which version of a map a command names is decided once; four
    senders decided it on their own."""
    return [
        f"{name}:{node.lineno}: use {IN_ONE_PLACE[used][1]}"
        for name, node in _nodes(modules, ast.Name, ast.Attribute)
        if (used := getattr(node, "attr", None) or getattr(node, "id", "")) in IN_ONE_PLACE
        and name not in IN_ONE_PLACE[used][0]
    ]


#: Blocks of the robot's state that one module reads, and that module. A recording
#: for a bug report copies them whole.
ONE_READER: dict[str, str] = {
    "cleanMissionStatus": "mission_status.py",
    "lastCommand": "robot_command.py",
    "active_pmapv_details": "robot_map.py",
    "p2maps": "robot_map.py",
    "mopReady": "robot_parts.py",
    "batInfo": "robot_parts.py",
}


def state_blocks_have_one_reader(modules: Modules) -> list[str]:
    """A block of the state is read by its attributes, so that mypy finds a wrong
    name; a misspelt key reads as a robot that has said nothing."""
    return [
        f"{name}:{node.lineno}: read it with {ONE_READER[node.value]}"
        for name, node in _nodes(modules, ast.Constant)
        if isinstance(node.value, str) and node.value in ONE_READER
        and name not in (ONE_READER[node.value], "mission_recorder.py")
    ]


def room_names_through_the_helper(modules: Modules) -> list[str]:
    """`{r["id"]: r["name"] ...}` knows the active map only. Three of four
    copies kept that limit when the fourth lost it."""
    found = []
    for name, node in _nodes(modules, ast.DictComp):
        pair = [part.slice.value if isinstance(part, ast.Subscript) and isinstance(part.slice, ast.Constant)
                else None for part in (node.key, node.value)]
        if pair == ["id", "name"] and name != "room_cleaning.py":
            found.append(f"{name}:{node.lineno}: use region_names_across_maps()")
    return found


def positions_through_the_helper(modules: Modules) -> list[str]:
    """The map swaps the axes of the robot's position in one place. A
    second one is how the tracker came to disagree with the map."""
    return [
        f"{name}:{node.lineno}: use pose_point_to_map_mm()"
        for name, node in _nodes(modules, ast.Call)
        if name == "image.py" and ast.unparse(node.func) == "point.get"
        and node.args and ast.unparse(node.args[0]) in {"'x'", "'y'"}
    ]


def _moved_to_rest(modules: Modules) -> set[str]:
    """The calls PrimeRest offers."""
    rest = {"prime_rest.py": modules.get("prime_rest.py", ast.Module([], []))}
    return {
        node.name for _, owner in _nodes(rest, ast.ClassDef) if owner.name == "PrimeRest"
        for node in owner.body if isinstance(node, _FUNCTIONS) and not node.name.startswith("_")
    }


def cloud_calls_through_rest(modules: Modules) -> list[str]:
    """What roombapy-prime moved to its REST client is not called on the
    robot any more: there it warns, and goes with 2.0."""
    moved = _moved_to_rest(modules)
    return [
        f"{name}:{node.lineno}: use prime_rest() for {_called(node)}"
        for name, node in _nodes(modules, ast.Call)
        if name != "prime_rest.py" and _called(node) in moved
        and isinstance(node.func, ast.Attribute)
        and re.search(r"robot$", ast.unparse(node.func.value))
    ]


def parts_are_reset_to_zero(modules: Modules) -> list[str]:
    """Only a replacement is recorded in the cloud: 0 percent used."""
    return [
        f"{name}:{node.lineno}: the counter is set to {ast.unparse(node.args[-1])}"
        for name, node in _nodes(modules, ast.Call)
        if _called(node) == "set_robot_part_counter" and name != "prime_rest.py"
        and node.args and ast.unparse(node.args[-1]) != "0"
    ]


# -- the actions ------------------------------------------------------------


def actions_go_through_the_guard(modules: Modules) -> list[str]:
    """An action is registered with the check that its robot is loaded."""
    return [f"{name}:{node.lineno}: registered without the check"
            for name, node in _nodes(modules, ast.Call)
            if ast.unparse(node.func) == "hass.services.async_register"
            and name in {"services.py", "prime_schedule_services.py"}]


def promised_answers_are_given(modules: Modules) -> list[str]:
    """An action registered with an answer returns one, or Home Assistant
    reports an error after it has done its work."""
    found = []
    for name, tree in modules.items():
        handlers = {
            ast.unparse(value)
            for _, call in _nodes({name: tree}, ast.Call)
            if any(k.arg == "supports_response" and not ast.unparse(k.value).endswith(".NONE")
                   for k in call.keywords)
            for value in call.args if isinstance(value, ast.Name)
        }
        found += [
            f"{name}:{node.lineno}: {node.name} returns nothing"
            for _, node in _nodes({name: tree}, ast.AsyncFunctionDef)
            if node.name in handlers and not any(
                isinstance(part, ast.Return) and part.value is not None for part in ast.walk(node))
        ]
    return found


# -- the entities -----------------------------------------------------------

#: Its icon follows the kind of the chosen room, one of the user's own.
ICON_BY_CHOICE = {"CloudSmartZoneSelect"}


def icons_are_in_icons_json(modules: Modules) -> list[str]:
    """An icon set in code wins over icons.json, and no theme or state can
    change it."""
    allowed = {
        id(part) for _, owner in _nodes(modules, ast.ClassDef) if owner.name in ICON_BY_CHOICE
        for part in ast.walk(owner)
    }
    found = []
    for name, node in _nodes(modules, ast.Assign, ast.AnnAssign, ast.FunctionDef, ast.Call):
        if isinstance(node, ast.FunctionDef):
            sets = node.name == "icon"
        elif isinstance(node, ast.Call):
            sets = {"key", "icon"} <= {k.arg for k in node.keywords}
        else:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            sets = node.value is not None and any(
                (getattr(t, "attr", None) or getattr(t, "id", "")) == "_attr_icon" for t in targets)
        if sets and id(node) not in allowed:
            found.append(f"{name}:{node.lineno}: put the icon in icons.json")
    return found


def time_spans_are_durations(modules: Modules) -> list[str]:
    """A sensor that measures a time is a DURATION: Home Assistant formats
    it and offers other units. Seventeen were not."""
    found = []
    for name, node in _nodes(modules, ast.Call):
        given = {k.arg: ast.unparse(k.value) for k in node.keywords}
        unit = given.get("native_unit_of_measurement", "")
        if "key" in given and (unit.startswith("UnitOfTime.") or unit in {"'d'", "'h'", "'min'", "'s'"}) and (
            given.get("device_class") != "SensorDeviceClass.DURATION"
        ):
            found.append(f"{name}:{node.lineno}: {given['key']} needs SensorDeviceClass.DURATION")
    return found


def platforms_limit_their_calls(modules: Modules) -> list[str]:
    """Each platform says how many calls it sends at once."""
    return [
        f"{name}: no PARALLEL_UPDATES"
        for name, tree in modules.items()
        if name.removesuffix(".py") in PLATFORMS and not any(
            getattr(target, "id", "") == "PARALLEL_UPDATES"
            for node in tree.body if isinstance(node, ast.Assign) for target in node.targets)
    ]


# -- what nothing uses ------------------------------------------------------

#: Home Assistant calls or reads these by their name.
READ_BY_NAME = {"CONFIG_SCHEMA", "SCAN_INTERVAL", "_async_setup", "_async_update_data"}

#: Where a value comes from, or why it is left out: written beside the
#: table it explains, and read by its tests and by check_vendor_value_tables.py.
READ_BY_CHECKS = {
    "OWN_ERROR_SOURCES", "GUIDE_ERROR_SOURCES", "VENDOR_ENUM_SOURCES", "VENDOR_VALUES_NOT_OFFERED",
    "_NOT_BACKED_UP",
}


def nothing_is_left_over(modules: Modules) -> list[str]:
    """A private function or a constant that nothing in the package names
    does nothing: three such functions were features that never ran. Its
    own tests are no use of it."""
    used: collections.Counter[str] = collections.Counter()
    for _, node in _nodes(modules, ast.Name, ast.Attribute, ast.alias, ast.Constant):
        if isinstance(node, ast.Name):
            # An assignment is no use.
            used[node.id] += isinstance(node.ctx, ast.Load)
        else:
            used[str(getattr(node, "attr", None) or getattr(node, "name", None) or getattr(node, "value", ""))] += 1
    defined = [
        (name, node.lineno, node.name) for name, node in _nodes(modules, *_FUNCTIONS)
        if node.name.startswith("_") and not node.name.startswith("__")
    ] + [
        (name, node.lineno, target.id)
        for name, tree in modules.items() for node in tree.body if isinstance(node, (ast.Assign, ast.AnnAssign))
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name) and target.id.isupper() and target.id != "PARALLEL_UPDATES"
    ]
    return [f"{name}:{line}: nothing uses {what}" for name, line, what in defined
            if not used[what] and what not in READ_BY_NAME | READ_BY_CHECKS]


def recorded_keys_are_read(modules: Modules) -> list[str]:
    """A recording for a bug report keeps no value the integration does
    not read."""
    kept = {
        str(part.value)
        for _, node in _nodes({"r": modules.get("mission_recorder.py", ast.Module([], []))}, ast.AnnAssign)
        if getattr(node.target, "id", "") == "REPORTED_KEYS"
        for part in ast.walk(node) if isinstance(part, ast.Constant)
    }
    others = {name: tree for name, tree in modules.items() if name != "mission_recorder.py"}
    read = {str(node.value) for _, node in _nodes(others, ast.Constant)}
    return [f"mission_recorder.py: nothing reads {key}" for key in sorted(kept - read)]


# -- what belongs to the entry ----------------------------------------------

#: Calls with a better form, and why.
NOT_CALLED = {
    "call_soon_threadsafe": "every callback runs on the event loop",
    "async_get_device_by_identifier":
        "not in the oldest Home Assistant supported; its arguments broke every entity in 4.1.3",
}

#: Started without an entry, because its action has none.
WITHOUT_AN_ENTRY = {("services.py", "_start_task")}


def tasks_belong_to_the_entry(modules: Modules) -> list[str]:
    """A task is started on the entry: one started on hass outlives a
    reload, and saved a closed store or started a robot that was gone."""
    allowed = {
        id(call)
        for name, function in _nodes(modules, *_FUNCTIONS) if (name, function.name) in WITHOUT_AN_ENTRY
        for call in ast.walk(function)
    }
    return [
        f"{name}:{node.lineno}: use entry.async_create_task"
        for name, node in _nodes(modules, ast.Call)
        if _called(node) == "async_create_task" and id(node) not in allowed
        and isinstance(node.func, ast.Attribute)
        and ast.unparse(node.func.value).rsplit(".", 1)[-1].endswith("hass")
    ]


def calls_with_a_better_form(modules: Modules) -> list[str]:
    """Some calls work here and fail or do nothing on another Home
    Assistant."""
    return [f"{name}:{node.lineno}: {_called(node)}: {NOT_CALLED[_called(node)]}"
            for name, node in _nodes(modules, ast.Call) if _called(node) in NOT_CALLED]


#: (method, key): the robot takes the write and drops it, measured on an
#: i3 (@AlakazipLabs) and a Combo. The first four go with their partner.
DROPPED_WHEN_ALONE = {
    ("set_preference", "noAutoPasses"), ("set_preference", "twoPass"),
    ("set_preference", "vacHigh"), ("set_preference", "carpetBoost"),
    ("set_preference", "noPP"), ("set_setting", "padWetness"),
}

#: Where quiet hours are written, and what carries the call.
WRITE_QUIET_HOURS = {"services.py", "prime_rest.py"}


def writes_that_do_something(modules: Modules) -> list[str]:
    """No setting is written the way a robot ignores without an error, and
    quiet hours only from the action that says what it does not promise: a
    robot was seen cleaning inside hours it had accepted."""
    found = []
    for name, node in _nodes(modules, ast.Call):
        key = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else None
        if (_called(node), key) in DROPPED_WHEN_ALONE:
            found.append(f"{name}:{node.lineno}: the robot drops {key} when it comes alone")
        if _called(node) == "set_dnd_settings" and name not in WRITE_QUIET_HOURS:
            found.append(f"{name}:{node.lineno}: quiet hours are written by the action only")
    return found


def pushed_data_is_not_refreshed(modules: Modules) -> list[str]:
    """The status of a Prime robot is pushed. Its coordinator has nothing
    to fetch, and a refresh asked of it raises."""
    asks = {"async_request_refresh", "async_refresh", "async_config_entry_first_refresh"}
    found = []
    for name, function in _nodes(modules, *_FUNCTIONS):
        # The coordinator, or a name given to it in this function.
        pushed = {"prime_status_coordinator"} | {
            target.id for node in ast.walk(function) if isinstance(node, ast.Assign)
            if ast.unparse(node.value).endswith("prime_status_coordinator")
            for target in node.targets if isinstance(target, ast.Name)
        }
        found += [
            f"{name}:{node.lineno}: the status coordinator is pushed to"
            for node in ast.walk(function)
            if isinstance(node, ast.Call) and _called(node) in asks and isinstance(node.func, ast.Attribute)
            and ast.unparse(node.func.value).rsplit(".", 1)[-1] in pushed
        ]
    return found


_STORED = re.compile(r"(roomba_plus_[a-z_]+?)_\{[a-z_.]*entry_id\}")


def stored_files_are_removed(modules: Modules) -> list[str]:
    """Every file of an entry is in _STORAGE_KEYS_TO_REMOVE. The picture of
    the map, a floor plan of someone's home, once stayed behind."""
    removed: set[str] = set()
    listed: set[int] = set()
    for _, node in _nodes(modules, ast.AnnAssign):
        if getattr(node.target, "id", "") == "_STORAGE_KEYS_TO_REMOVE":
            for part in ast.walk(node):
                listed.add(id(part))
                if isinstance(part, ast.Constant) and (key := _STORED.fullmatch(str(part.value))):
                    removed.add(key[1])
    # A task's name looks the same.
    listed |= {id(node.value) for _, node in _nodes(modules, ast.keyword) if node.arg == "name"}
    stored: dict[str, str] = {}
    for name, text in _nodes(modules, ast.JoinedStr, ast.Constant):
        written = ast.unparse(text)[2:-1] if isinstance(text, ast.JoinedStr) else str(text.value)
        if id(text) not in listed and (key := _STORED.fullmatch(written)):
            stored[key[1]] = f"{name}:{text.lineno}"
    for name, prefix in _nodes(modules, ast.Assign, ast.AnnAssign):
        targets = prefix.targets if isinstance(prefix, ast.Assign) else [prefix.target]
        if isinstance(prefix.value, ast.Constant) and any(
            getattr(t, "id", "").endswith("STORAGE_KEY_PREFIX") for t in targets
        ):
            stored[str(prefix.value.value)] = f"{name}:{prefix.lineno}"
    return [f"{where}: {key} stays behind when the entry is removed"
            for key, where in stored.items() if key not in removed]


#: Checked by hand. The vacuum takes the entry optionally and asks before
#: each use; the other is no entity, only its subclasses read the entry.
READS_IT_SAFELY = {"IRobotVacuum", "PrimeRoomCleaning"}


def _takes_the_entry(init: ast.FunctionDef) -> bool:
    """The entry is a parameter without a default, and is kept or passed on."""
    arguments = [a.arg for a in init.args.args]
    if "config_entry" not in arguments[:len(arguments) - len(init.args.defaults)]:
        return False
    return any(
        (isinstance(n, ast.Attribute) and n.attr in ("_config_entry", "_entry")
         and isinstance(n.ctx, ast.Store))
        or (_called(n) == "__init__" and isinstance(n, ast.Call)
            and (len(n.args) >= 3 or "config_entry" in {k.arg for k in n.keywords}))
        for n in ast.walk(init)
    )


def readers_have_an_entry(modules: Modules) -> list[str]:
    """A class that reads `_config_entry` is given one, itself or through a
    base. The field is declared as never None, so mypy does not see the
    difference; six crashes came from it."""
    classes = {node.name: (name, node) for name, node in _nodes(modules, ast.ClassDef)}

    def given(name: str, seen: frozenset[str] = frozenset()) -> bool:
        if name in seen or name not in classes:
            return False
        node = classes[name][1]
        return any(
            isinstance(f, ast.FunctionDef) and f.name == "__init__" and _takes_the_entry(f)
            for f in node.body
        ) or any(given(getattr(b, "attr", getattr(b, "id", "")), seen | {name}) for b in node.bases)

    return [
        f"{module}:{node.lineno} {name}: reads _config_entry and may have none"
        for name, (module, node) in classes.items()
        if name not in READS_IT_SAFELY and not given(name) and any(
            isinstance(n, ast.Attribute) and n.attr in ("_config_entry", "_entry")
            and isinstance(n.ctx, ast.Load) for n in ast.walk(node))
    ]


# -- the tests --------------------------------------------------------------


def no_test_hides_another(modules: Modules) -> list[str]:
    """Of two definitions of one name in a file, the first never runs, and
    nothing says so. Merging two files lost eight tests that way."""
    found = []
    for name, tree in modules.items():
        counts = collections.Counter(
            node.name for node in tree.body if isinstance(node, (*_FUNCTIONS, ast.ClassDef))
        )
        found += [f"{name}: {what} is defined {n} times" for what, n in counts.items() if n > 1]
    return found


_THROUGH_INIT = re.compile(r"roomba_plus\.__init__\b")


def no_import_through_init(modules: Modules) -> list[str]:
    """`roomba_plus.__init__` loads a second copy of the module, and a
    patch on it patches nothing the code uses."""
    found = []
    for name, node in _nodes(modules, ast.ImportFrom, ast.Import, ast.Constant):
        if name in WRITES_FAULTS:
            continue
        if isinstance(node, ast.ImportFrom):
            wrong = bool(_THROUGH_INIT.search(node.module or "")) or (
                any(alias.name == "__init__" for alias in node.names))
        elif isinstance(node, ast.Import):
            wrong = any(_THROUGH_INIT.search(alias.name) for alias in node.names)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            wrong = bool(re.match(r"[\w.]*roomba_plus\.__init__\b", node.value))
        else:
            continue
        if wrong:
            found.append(f"{name}:{node.lineno}: import the package itself, not its __init__")
    return found


def no_test_changes_a_class(modules: Modules) -> list[str]:
    """`type(sensor).x = ...` changes the class for every later test."""
    return [
        f"{name}:{node.lineno}: use monkeypatch"
        for name, node in _nodes(modules, ast.Attribute)
        if isinstance(node.ctx, ast.Store) and _called(node.value) == "type"
        and re.fullmatch(r"sensor|entity|e|s|b|button|switch", ast.unparse(cast(ast.Call, node.value).args[0]))
    ]


def clients_have_real_names(modules: Modules) -> list[str]:
    """A plain mock in place of a library's client answers any name and any
    argument: a test asserted for months that `update_settings` is not
    called, which no client has."""
    names = re.compile(r"\w*(?:robot|roomba|client)|(?:\w*_)?(?:rest|api)|vacuum")
    return [f"{at}: use a stand-in of tests/clients.py" for at in _plain_mocks(modules, names)]


def entries_have_real_names(modules: Modules) -> list[str]:
    """A plain mock in place of a config entry or its runtime data has
    every field filled, whatever the robot is: checks that exist for a
    missing coordinator or store never ran."""
    names = re.compile(r"_?(?:config_)?entry|runtime_data")
    return [f"{at}: use make_entry() of tests/config_entries.py or runtime_data() of tests/runtime_data.py"
            for at in _plain_mocks({n: t for n, t in modules.items() if n != "config_entries.py"}, names)]


def _plain_mocks(modules: Modules, names: re.Pattern[str]) -> list[str]:
    """Where a plain mock is given to something of these names."""
    found = []
    for name, node in _nodes(modules, ast.Assign, ast.keyword):
        targets = node.targets if isinstance(node, ast.Assign) else [node]
        called = {getattr(target, "attr", None) or getattr(target, "id", None) or getattr(target, "arg", None)
                  for target in targets}
        if (
            _called(node.value) in ("MagicMock", "AsyncMock", "Mock")
            and any(names.fullmatch(target or "") for target in called)
        ):
            found.append(f"{name}:{node.value.lineno}")
    return found


def runtime_checks_exist(modules: Modules) -> list[str]:
    """Each target in FOLLOWED_AT_RUNTIME has the test it names."""
    tests = {node.name for _, node in _nodes(modules, *_FUNCTIONS)}
    return [f"FOLLOWED_AT_RUNTIME names {test}, which does not exist"
            for test in FOLLOWED_AT_RUNTIME.values() if test not in tests]


#: Its cases are the faults, written out.
WRITES_FAULTS = {"test_guards_can_fail.py"}

Rule = Callable[[Modules], list[str]]

PACKAGE_RULES: tuple[Rule, ...] = (
    store_privates, success_after_the_risk, both_outcomes_recorded,
    timestamps_catch_overflow, empty_text_is_not_none, warnings_name_their_cause,
    defined_once, no_copied_functions, scheduled_on_the_loop,
    runtime_data_has_the_name, runtime_data_is_used, battery_contact_in_one_place,
    phases_in_const, hours_through_the_helper, prime_platforms_are_listed,
    prime_ids_in_prime_classes, tasks_belong_to_the_entry, calls_with_a_better_form,
    stored_files_are_removed, readers_have_an_entry, writes_that_do_something,
    pushed_data_is_not_refreshed, an_entry_has_no_hass, no_whole_record_in_the_log,
    in_one_place, state_blocks_have_one_reader, room_names_through_the_helper, positions_through_the_helper,
    cloud_calls_through_rest, parts_are_reset_to_zero, actions_go_through_the_guard,
    promised_answers_are_given, icons_are_in_icons_json, time_spans_are_durations,
    platforms_limit_their_calls,
    nothing_is_left_over, recorded_keys_are_read,
)
TEST_RULES: tuple[Rule, ...] = (
    no_test_hides_another, no_import_through_init, runtime_checks_exist, tests_set_what_exists,
    no_test_changes_a_class, clients_have_real_names,
    entries_have_real_names,
)


def modules_in(folder: Path) -> Modules:
    return {p.name: ast.parse(p.read_text(encoding="utf-8")) for p in sorted(folder.glob("*.py"))}


def main() -> int:
    # Two million small nodes that all stay: collecting takes half the run.
    gc.disable()
    failed = 0
    for folder, rules in ((PACKAGE, PACKAGE_RULES), (TESTS, TEST_RULES)):
        modules = modules_in(folder)
        for rule in rules:
            if findings := rule(modules):
                failed += len(findings)
                print(f"{rule.__name__}: {' '.join((rule.__doc__ or '').split())}")
                for line in findings:
                    print(f"    {line}")
    if failed:
        print(f"::error::{failed} place(s) break a rule of the package")
        return 1
    print(f"OK: {len(PACKAGE_RULES) + len(TEST_RULES)} rules of the package hold.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
