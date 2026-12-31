"""The code and the pages of docs/development/ must find each other.

WHY.

A long reason stands once, on the page of its topic, and the code points
to it by page and heading. The page says in
turn which function does it. A renamed heading or function would leave
either side pointing at nothing, and no test runs a comment.

WHAT IS CHECKED.

- Every page under docs/ named in the integration, the scripts and the tests
  exists, and so does the heading after its `#`.
- Every module, function, class and constant a `**Code:**` paragraph or the
  table "Before you change something" on a page of docs/development/ names
  exists, tests included, and so does every module and
  every recording the page names elsewhere.
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_markdown_links import heading_slugs  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent

_POINTER = re.compile(r"\bdocs/[\w./-]+\.md(?:#[\w-]+)?")
#: A `**Code:**` paragraph, up to the next empty line.
_CODE = re.compile(r"^\*\*Code:\*\*(.*?)(?:\n\s*\n|\Z)", re.MULTILINE | re.DOTALL)
#: The table from an intention to its function, tests and recording.
_CHANGE = re.compile(r"^## Before you change something\n(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)
_NAME = re.compile(r"`([^`]+)`")
#: Its test hands this check pages that do not exist.
_OWN_TEST = "test_guards_can_fail.py"


def broken_pointers(root: Path) -> list[str]:
    found: list[str] = []
    slugs: dict[Path, set[str]] = {}
    for folder in ("custom_components", "scripts", "tests"):
        for source in sorted((root / folder).rglob("*.py")):
            if source.name == _OWN_TEST:
                continue
            text = source.read_text(encoding="utf-8")
            for match in _POINTER.finditer(text):
                page, _, heading = match.group().partition("#")
                line = text.count("\n", 0, match.start()) + 1
                where = f"{source.relative_to(root)}:{line}"
                target = root / page
                if not target.exists():
                    found.append(f"{where}: {page} does not exist")
                elif heading:
                    if target not in slugs:
                        slugs[target] = heading_slugs(target)
                    if heading not in slugs[target]:
                        found.append(f"{where}: {page} has no heading #{heading}")
    return found


def _names(package: Path) -> set[str]:
    """Every module, function, class, attribute and constant of the package."""
    names: set[str] = set()
    for source in package.glob("*.py"):
        names.add(source.name)
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(node.name)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                names.add(node.id)
    return names


def unknown_names(root: Path) -> list[str]:
    names = _names(root / "custom_components" / "roomba_plus")
    tests = _names(root / "tests")
    recordings = {p.name for p in (root / "tests" / "fixtures").rglob("*.json")}
    found: list[str] = []
    for page in sorted((root / "docs" / "development").glob("*.md")):
        text = page.read_text(encoding="utf-8")
        where = page.relative_to(root)
        for paragraph in _CODE.findall(text):
            for name in _NAME.findall(paragraph):
                found.extend(
                    f"{where}: the code has no `{part}`"
                    for part in ([name] if name.endswith(".py") else name.split("."))
                    if part not in names
                )
        for table in _CHANGE.findall(text):
            found.extend(
                f"{where}: neither the code nor the tests have `{name}`"
                for name in _NAME.findall(table)
                if name.removeprefix("tests/") not in names | tests
            )
        for name in _NAME.findall(text):
            if re.fullmatch(r"[a-z_0-9]+\.py", name) and name not in names | tests \
                    and not (root / "scripts" / name).exists():
                found.append(f"{where}: there is no module `{name}`")
            if re.fullmatch(r"\w+\.json", name) and name not in recordings:
                found.append(f"{where}: there is no recording `{name}`")
    return sorted(set(found))


def main() -> int:
    found = broken_pointers(ROOT) + unknown_names(ROOT)
    if not found:
        print("The code and docs/development/ find each other.")
        return 0
    print("Pointers that lead nowhere:\n")
    for line in found:
        print(f"  {line}")
    print("\nA renamed heading or function takes its pointers with it.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
