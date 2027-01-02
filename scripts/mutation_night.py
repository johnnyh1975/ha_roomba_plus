#!/usr/bin/env python3
"""Nightly mutation run over what changed since the last release.

    python scripts/mutation_night.py [MINUTES] > survivors.md
    python scripts/mutation_night.py requirements    # what the CI tests with

One module after the other, each with its own tests only: the whole suite takes longer to
measure than all of them. First the modules that somebody touched in the last day, then the
others, until the time is up. Only the changed lines are mutated.

A survivor is a hint for somebody who reads it, never a failure: docs/MUTATION_TESTING.md.
It changes pyproject.toml and the sources, so use it in a copy or in the CI."""
from __future__ import annotations

import ast
import copy
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tokenize
from collections import Counter
from itertools import zip_longest
from pathlib import Path

ROOT = Path(__file__).parent.parent
PACKAGE = "custom_components/roomba_plus"
SURVIVED, NO_TEST = 0, 33
#: What mutmut says when no test reaches a changed line, or no line can be changed.
NOTHING_REACHED = "we could not find any test case for any mutant"
#: A job summary holds 1 MB; a list this long is not read either.
MOST_ROWS = 400
#: One large module must not take the night of all others.
MODULE_MINUTES = 25
#: mutmut rewrites the source that these read.
LEFT_OUT = {"test_guards_can_fail.py", "test_translations.py"}

Row = tuple[str, int, str, str, str]


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def changed_modules(root: Path = ROOT) -> list[str]:
    """What differs from the last release tag, what was touched in the last day first."""
    release = _git(root, "describe", "--tags", "--abbrev=0", "--match", "v*")
    changed = _git(root, "diff", "--name-only", "--diff-filter=d", release, "--",
                   f"{PACKAGE}/*.py").splitlines()
    lately = set(_git(root, "log", "--since=25 hours ago", "--name-only", "--format=",
                      "--", PACKAGE).splitlines())
    return sorted(changed, key=lambda name: (name not in lately, name))


def changed_lines(name: str, root: Path = ROOT) -> set[int]:
    release = _git(root, "describe", "--tags", "--abbrev=0", "--match", "v*")
    lines: set[int] = set()
    for hunk in re.finditer(r"^@@ .* \+(\d+)(?:,(\d+))? @@", _git(
            root, "diff", "--unified=0", release, "--", name), re.M):
        first = int(hunk[1])
        lines |= set(range(first, first + int(hunk[2] or 1)))
    return lines


def leave_alone(source: str, changed: set[int]) -> str:
    """The source with a mark for mutmut at every line that is not in `changed`. A line that
    ends within a text, or goes on with a backslash, cannot take one."""
    lines = source.splitlines()
    closed = set(range(1, len(lines) + 1))
    start = None
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == getattr(tokenize, "FSTRING_START", -1) and start is None:
            start = token.start[0]
        elif token.type == getattr(tokenize, "FSTRING_END", -1) and start is not None:
            closed -= set(range(start, token.end[0]))
            start = None
        elif token.type == tokenize.STRING:
            closed -= set(range(token.start[0], token.end[0]))
    return "\n".join(
        f"{line}  # pragma: no mutate"
        if number in closed - changed and line.strip() and not line.endswith("\\") else line
        for number, line in enumerate(lines, 1)) + "\n"


def tests_of(name: str, root: Path = ROOT) -> list[str]:
    """Its own test file, or those that import it."""
    module = Path(name).stem
    own = root / "tests" / f"test_{module}.py"
    if own.is_file() and own.name not in LEFT_OUT:
        return [f"tests/{own.name}"]
    imports = re.compile(rf"roomba_plus(\.| import (\(\s*)?(\w+,\s*)*){re.escape(module)}\b")
    return [f"tests/{test.name}" for test in sorted((root / "tests").glob("test_*.py"))
            if test.name not in LEFT_OUT and imports.search(test.read_text(encoding="utf-8"))]


def narrow(config: str, name: str, tests: list[str]) -> str:
    """`pyproject.toml` for a run over this module and its tests only."""
    section = "[tool.mutmut]\n"
    if section not in config:
        raise SystemExit("pyproject.toml has no [tool.mutmut]")
    return config.replace(section, (
        f"{section}only_mutate = {json.dumps([name])}\n"
        f"pytest_add_cli_args_test_selection = {json.dumps(tests)}\n"
        "timeout_multiplier = 5.0\n"), 1)


def _functions(made: str) -> dict[str, tuple[list[str], str]]:
    """Each function of a mutated module: its lines, and its code with every text for people
    emptied. A text without a blank can be a key, and a wrong key is a fault."""
    found = {}
    for function in ast.walk(copy.deepcopy(ast.parse(made))):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        name, function.name = function.name, "_"
        if ast.get_docstring(function) is not None:
            del function.body[0]
        lines = ast.unparse(function).splitlines()
        for one in ast.walk(function):
            if isinstance(one, ast.Constant) and isinstance(one.value, str) and " " in one.value:
                one.value = ""
        found[name] = (lines, ast.dump(function))
    return found


def survivors(mutants: Path) -> tuple[list[Row], Counter[str]]:
    """Each survivor that changes more than a text: module, line, function, before, after.
    And how many there are of each outcome."""
    rows, counted = [], Counter[str]()
    for meta in sorted(mutants.rglob("*.py.meta")):
        results = json.loads(meta.read_text(encoding="utf-8"))
        functions = _functions(meta.with_suffix("").read_text(encoding="utf-8"))
        for key, code in results["exit_code_by_key"].items():
            if code not in (SURVIVED, NO_TEST):
                counted["not run" if code is None else "noticed"] += 1
                continue
            name = key.rpartition(".")[2]
            plain = name.rpartition("__mutmut_")[0]
            before, before_code = functions[f"{plain}__mutmut_orig"]
            after, after_code = functions[name]
            if before_code == after_code:
                counted["only a text"] += 1
                continue
            counted["survived" if code == SURVIVED else "no test"] += 1
            old, new = next(pair for pair in zip_longest(before, after, fillvalue="")
                             if pair[0] != pair[1])
            rows.append((
                str(meta.with_suffix("").relative_to(mutants)),
                results.get("source_span_by_key", {}).get(key, [0])[0],
                plain.removeprefix("x").removeprefix("_").strip("ǁ").replace("ǁ", "."),
                old.strip(), new.strip()))
    return sorted(rows), counted


def mutate(name: str, seconds: float, config: str) -> tuple[list[Row], Counter[str], str]:
    """One module: its survivors, the outcomes, and what went wrong. New lines that mutmut
    cannot change, such as comments, are nothing wrong."""
    path, tests, said = ROOT / name, tests_of(name), ""
    source = path.read_text(encoding="utf-8")
    if not tests:
        return [], Counter(), "no tests of its own"
    shutil.rmtree(ROOT / "mutants", ignore_errors=True)
    (ROOT / "pyproject.toml").write_text(narrow(config, name, tests), encoding="utf-8")
    path.write_text(leave_alone(source, changed_lines(name)), encoding="utf-8")
    try:
        done = subprocess.run(
            ["mutmut", "run", "--max-children", str(os.cpu_count() or 2)], cwd=ROOT,
            timeout=seconds, capture_output=True, text=True, errors="replace",
            env={**os.environ, "HYPOTHESIS_PROFILE": "mutation"})
        said = done.stdout + done.stderr
        wrong = "" if done.returncode == 0 else _last_words(said)
    except subprocess.TimeoutExpired:
        wrong = "not finished in its time"
    finally:
        path.write_text(source, encoding="utf-8")
        (ROOT / "pyproject.toml").write_text(config, encoding="utf-8")
    rows, counted = survivors(ROOT / "mutants")
    if NOTHING_REACHED in said:
        wrong = "no test reaches the new lines" if counted else ""
    return rows, counted, wrong


def looked_at(counted: Counter[str]) -> bool:
    """Whether a test ran against any change. Without that, "0 not noticed" says nothing."""
    return any(number for what, number in counted.items() if what != "not run")


def _last_words(said: str) -> str:
    failed = re.findall(r"^(?:FAILED|ERROR) .*", said, re.M)
    return (failed or said.replace("\r", "\n").strip().splitlines() or ["it ended"])[-1][:160]


def _around(old: str, new: str) -> tuple[str, str]:
    """Both, cut to what is near the place where they differ: a statement can be long."""
    start = max(0, len(os.path.commonprefix([old, new])) - 60)
    more = "… " if start else ""
    return more + old[start:start + 140], more + new[start:start + 140]


def report(rows: list[Row], counted: Counter[str], wrong: dict[str, str]) -> str:
    said = [
        "# What no test noticed", "",
        f"{counted.total()} changes to lines that are new since the last release: "
        + (", ".join(f"{number} {what}" for what, number in counted.most_common()) or "none")
        + ".", "",
    ]
    if wrong:
        said += ["## Not measured", "",
                 "Nothing below speaks for these modules, or not for all of their new lines.", ""]
        said += [f"- {Path(name).name}: {why}" for name, why in sorted(wrong.items())]
        said += [""]
    said += [
        "A line here is a hint, not a fault. Each module ran with its own tests only, so "
        "another test may notice it. Which ones get a test: "
        "[MUTATION_TESTING.md](https://github.com/johnnyh1975/ha_roomba_plus/blob/main/docs/"
        "MUTATION_TESTING.md#which-survivors-get-a-test).", "",
    ]
    module = ""
    for name, line, function, old, new in rows[:MOST_ROWS]:
        if name != module:
            module = name
            said += ["", f"## {Path(name).name}", "",
                     "| Line | In | Was | Nobody noticed |", "|---|---|---|---|"]
        cells = (text.replace("|", "\\|").replace("`", "'") for text in _around(old, new))
        said.append(f"| {line} | `{function}` | " + " | ".join(f"`{one}`" for one in cells) + " |")
    if len(rows) > MOST_ROWS:
        said += ["", f"{len(rows) - MOST_ROWS} more are not listed."]
    return "\n".join(said) + "\n"


def requirements(root: Path = ROOT) -> list[str]:
    """What the CI installs for its newer Home Assistant, from the lines of that job."""
    text = (root / ".github/workflows/validate.yml").read_text(encoding="utf-8")
    job = re.search(r"^  test-newer-ha:\n(.*?)^  [\w-]+:\n", text, re.M | re.S)
    if job is None:
        raise SystemExit("validate.yml has no job test-newer-ha")
    pins = re.findall(r'"([\w.-]+(?:\[\w+\])?==[\d.]+)"', job[1])
    return [pin for pin in pins if not pin.startswith("uv==")]


def main() -> int:
    if sys.argv[1:] == ["requirements"]:
        print(*requirements())
        return 0
    end = time.monotonic() + 60 * float(sys.argv[1] if len(sys.argv) > 1 else 180)
    config = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    rows: list[Row] = []
    counted, wrong = Counter[str](), dict[str, str]()
    modules = changed_modules()
    for name in modules:
        left = end - time.monotonic()
        if left < 60:
            wrong[name] = "the night was too short"
            continue
        began = time.monotonic()
        found, outcomes, why = mutate(name, min(left, 60 * MODULE_MINUTES), config)
        rows += found
        counted += outcomes
        if why:
            wrong[name] = why
        result = f"{len(found)} not noticed" if looked_at(outcomes) or not why else "NOT MEASURED"
        print(f"{Path(name).name}: {time.monotonic() - began:.0f} s, {outcomes.total()} changes, "
              f"{result} {why}", file=sys.stderr, flush=True)
    print(report(rows, counted, wrong))
    # Red only when nothing at all could be looked at: then the list is missing.
    return int(bool(wrong) and not looked_at(counted))


if __name__ == "__main__":
    sys.exit(main())
