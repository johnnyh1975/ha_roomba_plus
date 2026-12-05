#!/usr/bin/env python3
"""Build the two release ZIPs and refuse a wrong one.

    python scripts/build_release_zips.py v4.8.0 [--notes release-notes/v4.8.0.md]

writes, into the current directory:

* `ha_roomba_plus.zip`, what HACS installs: the bare files of
  `custom_components/roomba_plus/`, extracted as they are into the
  user's `custom_components/roomba_plus/` (`zip_release` strips no
  prefix). So `manifest.json` at the root, no `custom_components/`
  folder inside (the doubled nesting of v3.1.2) and no `hacs.json`
  (HACS reads it from the repository).
* `ha_roomba_plus-<tag>-full.zip`, the repository for review.

ONLY WHAT IS COMMITTED. The release workflow runs the test suite before
packing, from the same checkout, and pytest leaves `__pycache__` beside
every module it imports. The shell steps this replaces copied the trees
as they were: 4.7.1 shipped 118 `.pyc` entries among 284 files in the
HACS ZIP, 4.8.0b3 121 among 290, and the structure check knew nothing of
bytecode. `.gitignore` already named `__pycache__/`, but a copy of the
working tree does not ask Git. These ZIPs are built from `git ls-files`:
whatever the job leaves behind, and whatever `.gitignore` keeps out of
the repository, stays out of the release. A ZIP that has bytecode anyway
is refused.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import zipfile
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INTEGRATION = Path("custom_components") / "roomba_plus"

#: What the full ZIP holds, as the release has always shipped it.
FULL_DIRS = ("custom_components", "tests", "docs", "blueprints", "scripts", ".github")
FULL_FILES = ("hacs.json", "README.md", "pyproject.toml")

#: Never in a release, committed or not: interpreter and tool caches.
_SKIPPED_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
_SKIPPED_SUFFIXES = (".pyc", ".pyo")


def _packed(path: Path) -> bool:
    return not (
        any(part in _SKIPPED_DIRS for part in path.parts)
        or path.name.endswith(_SKIPPED_SUFFIXES)
    )


def _committed(root: Path) -> list[Path]:
    """The files Git tracks under `root`, relative to it, sorted."""
    listed = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        check=True, capture_output=True,
    ).stdout.decode()
    return sorted(Path(name) for name in listed.split("\0") if name)


def _files(root: Path, base: Path) -> Iterable[Path]:
    """The committed files under `base` (relative to `root`)."""
    return [p for p in _committed(root) if p.is_relative_to(base)]


def build_hacs_zip(root: Path, out: Path) -> None:
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in _files(root, INTEGRATION):
            zf.write(root / path, path.relative_to(INTEGRATION).as_posix())


def build_full_zip(root: Path, out: Path, notes: Path | None, tag: str) -> None:
    committed = _committed(root)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in committed:
            if path.parts[0] in FULL_DIRS:
                zf.write(root / path, path.as_posix())
        for name in FULL_FILES:
            zf.write(root / name, name)
        if notes is not None:
            zf.write(notes, f"RELEASE_NOTES_{tag}.md")


def problems(zip_path: Path, *, hacs: bool) -> list[str]:
    """What is wrong with a built ZIP, as messages; empty when nothing."""
    names = [n for n in zipfile.ZipFile(zip_path).namelist() if not n.endswith("/")]
    found: list[str] = []
    bytecode = [n for n in names if not _packed(Path(n))]
    if bytecode:
        found.append(
            f"{zip_path.name}: {len(bytecode)} bytecode or cache entries, "
            f"e.g. {bytecode[0]}"
        )
    if hacs:
        if "manifest.json" not in names:
            found.append(
                f"{zip_path.name}: no manifest.json at the root; is "
                "custom_components/roomba_plus/ wrapped instead of flattened?"
            )
        if any(n.startswith("custom_components/") for n in names):
            found.append(
                f"{zip_path.name}: a custom_components/ folder inside, the doubled "
                "nesting of v3.1.2; the ZIP holds the integration's bare files"
            )
        if "hacs.json" in names:
            found.append(
                f"{zip_path.name}: hacs.json inside; HACS reads it from the "
                "repository, never from the ZIP"
            )
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("tag")
    parser.add_argument("--notes", type=Path)
    args = parser.parse_args(argv)
    hacs = Path("ha_roomba_plus.zip")
    full = Path(f"ha_roomba_plus-{args.tag}-full.zip")
    build_hacs_zip(ROOT, hacs)
    build_full_zip(ROOT, full, args.notes, args.tag)
    found = problems(hacs, hacs=True) + problems(full, hacs=False)
    for message in found:
        print(f"::error::{message}")
    if found:
        return 1
    for path in (hacs, full):
        count = len(zipfile.ZipFile(path).namelist())
        print(f"OK: {path.name}, {count} files, no bytecode")
    return 0


if __name__ == "__main__":
    sys.exit(main())
