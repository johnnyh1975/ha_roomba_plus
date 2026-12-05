"""Tests for scripts/build_release_zips.py: the release ZIPs carry no bytecode."""

from __future__ import annotations

import importlib.util
import subprocess
import zipfile
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "build_release_zips.py"


def _module():
    spec = importlib.util.spec_from_file_location("build_release_zips", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tree(root: Path) -> None:
    """A checkout as the release job leaves it after the test suite: the
    committed files, plus bytecode, a pytest cache and a stray file."""
    integration = root / "custom_components" / "roomba_plus"
    integration.mkdir(parents=True)
    (integration / "__init__.py").write_text("")
    (integration / "manifest.json").write_text("{}")
    for name in ("tests", "docs", "blueprints", "scripts", ".github"):
        (root / name).mkdir()
        (root / name / "keep.txt").write_text("x")
    for name in ("hacs.json", "README.md", "pyproject.toml"):
        (root / name).write_text("{}")
    (root / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")
    git = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "tree"], check=True)
    # What the test run leaves behind.
    (integration / "__pycache__").mkdir()
    (integration / "__pycache__" / "__init__.cpython-313.pyc").write_bytes(b"\0")
    for name in ("tests", "docs", "blueprints", "scripts", ".github"):
        (root / name / "__pycache__").mkdir()
        (root / name / "__pycache__" / "keep.cpython-313.pyc").write_bytes(b"\0")
    (root / "tests" / ".pytest_cache").mkdir()
    (root / "tests" / ".pytest_cache" / "README.md").write_text("x")
    (integration / "left_behind.json").write_text("{}")


def _names(path: Path) -> list[str]:
    return zipfile.ZipFile(path).namelist()


def test_the_zips_leave_the_bytecode_of_the_test_run_out(tmp_path: Path) -> None:
    """4.7.1 and 4.8.0b3 shipped over a hundred .pyc entries each: the
    release job runs the tests from the checkout it packs. Only what is
    committed goes in, so a file the job leaves behind stays out too."""
    brz = _module()
    _tree(tmp_path / "repo")
    hacs, full = tmp_path / "hacs.zip", tmp_path / "full.zip"
    notes = tmp_path / "notes.md"
    notes.write_text("notes")
    brz.build_hacs_zip(tmp_path / "repo", hacs)
    brz.build_full_zip(tmp_path / "repo", full, notes, "v9.9.9")
    assert sorted(_names(hacs)) == ["__init__.py", "manifest.json"]
    assert not [n for n in _names(full) if "cache" in n or n.endswith(".pyc")]
    assert "RELEASE_NOTES_v9.9.9.md" in _names(full)
    assert "tests/keep.txt" in _names(full)
    assert brz.problems(hacs, hacs=True) == []
    assert brz.problems(full, hacs=False) == []


@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        (["manifest.json", "__pycache__/x.cpython-313.pyc"], "bytecode"),
        (["custom_components/roomba_plus/manifest.json"], "no manifest.json"),
        (["manifest.json", "custom_components/roomba_plus/x.py"], "doubled"),
        (["manifest.json", "hacs.json"], "hacs.json inside"),
    ],
)
def test_a_wrong_hacs_zip_is_refused(tmp_path: Path, entries: list[str], expected: str) -> None:
    brz = _module()
    path = tmp_path / "ha_roomba_plus.zip"
    with zipfile.ZipFile(path, "w") as zf:
        for name in entries:
            zf.writestr(name, "x")
    assert any(expected in message for message in brz.problems(path, hacs=True))


def test_main_builds_both_and_fails_on_a_problem(tmp_path: Path, monkeypatch) -> None:
    brz = _module()
    _tree(tmp_path / "repo")
    monkeypatch.setattr(brz, "ROOT", tmp_path / "repo")
    monkeypatch.chdir(tmp_path)
    assert brz.main(["v9.9.9"]) == 0
    assert (tmp_path / "ha_roomba_plus-v9.9.9-full.zip").exists()
    # Packed as the shell steps did, the working tree with its caches:
    # refused.
    monkeypatch.setattr(
        brz, "_committed",
        lambda root: sorted(p.relative_to(root) for p in root.rglob("*")
                            if p.is_file() and ".git" not in p.relative_to(root).parts[:1]),
    )
    assert brz.main(["v9.9.9"]) == 1
