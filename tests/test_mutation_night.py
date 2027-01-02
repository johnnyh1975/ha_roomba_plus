"""scripts/mutation_night.py: what a night looks at, and what its list says."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import tomllib
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "mutation_night.py"


@pytest.fixture(scope="module")
def night() -> ModuleType:
    spec = importlib.util.spec_from_file_location("mutation_night", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(folder: Path, *args: str, day: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=x", "-c", "user.email=user@example.com",
         "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
        cwd=folder, check=True, capture_output=True,
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "GIT_COMMITTER_DATE": day,
             "GIT_AUTHOR_DATE": day, "HOME": str(folder)})


def test_a_night_looks_at_the_changed_lines_the_newest_first(
    night: ModuleType, tmp_path: Path
) -> None:
    code = tmp_path / "custom_components/roomba_plus"
    code.mkdir(parents=True)
    long_ago, now = "2026-01-01T00:00:00Z", "now"
    for name in ("early.py", "late.py", "same.py", "gone.py"):
        (code / name).write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")
    _git(tmp_path, "init", day=long_ago)
    _git(tmp_path, "add", "-A", day=long_ago)
    _git(tmp_path, "commit", "-m", "1", day=long_ago)
    _git(tmp_path, "tag", "v1.0.0", day=long_ago)
    (code / "early.py").write_text("a = 1\nb = 5\nc = 3\n", encoding="utf-8")
    _git(tmp_path, "commit", "-am", "2", day=long_ago)
    (code / "late.py").write_text("a = 1\nb = 2\nc = 3\nd = 4\n", encoding="utf-8")
    (code / "gone.py").unlink()
    subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=user@example.com",
                    "-c", "commit.gpgsign=false", "commit", "-am", "3"],
                   cwd=tmp_path, check=True, capture_output=True)

    modules = night.changed_modules(tmp_path)

    assert [Path(name).name for name in modules] == ["late.py", "early.py"]
    assert night.changed_lines(modules[0], tmp_path) == {4}
    assert night.changed_lines(modules[1], tmp_path) == {2}


def test_lines_that_did_not_change_are_left_alone_and_mean_the_same(night: ModuleType) -> None:
    """A mark within a text would change it."""
    source = (
        'a = 1\nb = 2\ntext = """one\ntwo {a}\nthree"""\n'
        'made = f"""one {a}\n{b} two"""\n\nlong = a + \\\n    b\n')
    marked = night.leave_alone(source, {2})

    plain: dict[str, object] = {}
    with_marks: dict[str, object] = {}
    exec(source, plain)
    exec(marked, with_marks)
    assert [with_marks[name] for name in ("text", "made", "long")] == [
        plain[name] for name in ("text", "made", "long")]
    lines = marked.splitlines()
    assert lines[0] == "a = 1  # pragma: no mutate"
    assert lines[1] == "b = 2"
    assert lines[4] == 'three"""  # pragma: no mutate'


def test_a_module_runs_with_its_own_tests(night: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    for name, text in {
        "test_own.py": "", "test_other.py": "from custom_components.roomba_plus.smooth import x",
        "test_third.py": "from custom_components.roomba_plus import merge, smooth",
        "test_fourth.py": "from custom_components.roomba_plus import smoothest",
    }.items():
        (tmp_path / "tests" / name).write_text(text, encoding="utf-8")
    package = "custom_components/roomba_plus"
    assert night.tests_of(f"{package}/own.py", tmp_path) == ["tests/test_own.py"]
    assert night.tests_of(f"{package}/smooth.py", tmp_path) == [
        "tests/test_other.py", "tests/test_third.py"]
    assert night.tests_of(f"{package}/peaks.py", tmp_path) == []


def test_the_run_is_narrowed_in_the_configuration(night: ModuleType) -> None:
    config = '[tool.ruff]\n\n[tool.mutmut]\nsource_paths = ["custom_components/roomba_plus/"]\n'
    mutmut = tomllib.loads(night.narrow(config, "a.py", ["tests/test_a.py"]))["tool"]["mutmut"]
    assert mutmut["only_mutate"] == ["a.py"]
    assert mutmut["pytest_add_cli_args_test_selection"] == ["tests/test_a.py"]
    assert mutmut["source_paths"] == ["custom_components/roomba_plus/"]


def test_it_tests_with_what_the_newer_ci_job_installs(night: ModuleType, tmp_path: Path) -> None:
    (tmp_path / ".github/workflows").mkdir(parents=True)
    (tmp_path / ".github/workflows/validate.yml").write_text(
        'jobs:\n'
        '  test-newer-ha:\n    steps:\n      - run: pip install "uv==1.0"\n'
        '      - run: uv pip install "newer-ha==2.0" "maps[map]==1.2.0"\n'
        '  tests:\n    steps:\n      - run: uv pip install "older-ha==1.0"\n', encoding="utf-8")
    assert night.requirements(tmp_path) == ["newer-ha==2.0", "maps[map]==1.2.0"]


def test_the_list_has_gaps_and_no_changed_texts(night: ModuleType, tmp_path: Path) -> None:
    """A key is a gap, a sentence is not. A long statement shows the place that differs."""
    many = ", ".join(f"'key{number}': {number}" for number in range(40))
    bodies = {
        "orig": f'return say("no such room", data["rid"], {{{many}}})',
        "1": f'return say("XXno such roomXX", data["rid"], {{{many}}})',
        "2": f'return say("no such room", data["rid"], {{{many.replace("30", "None")}}})',
        "3": "return None",
    }
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg/a.py").write_text("\n".join(
        f"def x_find__mutmut_{name}(data):\n    {body}" for name, body in bodies.items()),
        encoding="utf-8")
    key = "pkg.a.x_find__mutmut_"
    (tmp_path / "pkg/a.py.meta").write_text(json.dumps({
        "exit_code_by_key": {f"{key}1": 0, f"{key}2": 0, f"{key}3": 1},
        "source_span_by_key": {f"{key}2": [7, 4, 7, 9]},
    }), encoding="utf-8")

    rows, counted = night.survivors(tmp_path)
    said = night.report(rows, counted, {"x/b.py": "the night was too short"})

    assert counted == {"only a text": 1, "survived": 1, "noticed": 1}
    assert len(rows) == 1
    row = next(line for line in said.splitlines() if line.startswith("| 7 |"))
    assert "30" in row and "None" in row and len(row) < 330
    assert said.index("- b.py: the night was too short") < said.index("| 7 |")


@pytest.mark.parametrize(("output", "changes", "why", "looked_at"), [
    ("FAILED tests/test_a.py::test_x - boom", {"a": None}, "FAILED tests/test_a.py::test_x - boom",
     False),
    ("because we could not find any test case for any mutant. x", {"a": None},
     "no test reaches the new lines", False),
    ("because we could not find any test case for any mutant. x", {}, "", False),
    ("it ended", {"a": 1, "b": None}, "it ended", True),
])
def test_a_module_that_was_not_measured_says_so(
    night: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    output: str, changes: dict[str, int | None], why: str, looked_at: bool,
) -> None:
    """Its tests broke before the first change: "0 not noticed" looked like a good result.
    New lines that are only comments are nothing missing."""
    (tmp_path / "a.py").write_text("a = 1\n", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[tool.mutmut]\n", encoding="utf-8")

    def mutmut(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        (tmp_path / "mutants").mkdir()
        (tmp_path / "mutants/a.py").write_text("", encoding="utf-8")
        (tmp_path / "mutants/a.py.meta").write_text(
            json.dumps({"exit_code_by_key": changes}), encoding="utf-8")
        return subprocess.CompletedProcess([], 1, output, "")

    monkeypatch.setattr(night, "ROOT", tmp_path)
    monkeypatch.setattr(night, "tests_of", lambda _name: ["tests/test_a.py"])
    monkeypatch.setattr(night, "changed_lines", lambda _name: {1})
    monkeypatch.setattr(night.subprocess, "run", mutmut)
    rows, counted, wrong = night.mutate("a.py", 60, "[tool.mutmut]\n")

    assert (rows, wrong, night.looked_at(counted)) == ([], why, looked_at)
