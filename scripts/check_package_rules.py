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
)
TEST_RULES: tuple[Rule, ...] = (
    no_test_hides_another, no_import_through_init, runtime_checks_exist,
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
