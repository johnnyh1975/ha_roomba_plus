"""No new long comment, and none of the known ones comes back.

WHY.

Two fifths of the integration's lines were comments and docstrings, and
most of them told how a fault was found (#352). A reason that needs more
than three lines, or holds in several places, belongs on a page of
docs/development/, where it stands once and is found
(docs/development/README.md#what-goes-where).

A RATCHET, NOT A CLEAN-UP, like check_function_size.py. Each module keeps
the count it has in `KNOWN`; it may only go down.

WHAT COUNTS. A comment of more than three lines in a row, and a docstring
of more than six. A short comment is always welcome: this check does
not count comments, only long ones.
"""

from __future__ import annotations

import ast
import io
import tokenize
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "custom_components" / "roomba_plus"

#: Up to this many lines are fine.
COMMENT_LINES = 3
DOCSTRING_LINES = 6


class Counts(NamedTuple):
    """How many long comments and long docstrings a module has."""

    comments: int
    docstrings: int = 0


#: What each module still has. Lower a number when you shorten one; a
#: module without a long comment or docstring leaves the table.
KNOWN: dict[str, Counts] = {
}


def long_blocks(path: Path) -> tuple[list[int], list[int]]:
    """The first lines of the long comments and of the long docstrings."""
    source = path.read_text(encoding="utf-8")
    alone = [
        token.start[0]
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT and not token.line[: token.start[1]].strip()
    ]
    comments: list[int] = []
    start = previous = -1
    for line in [*alone, -1]:
        if line != previous + 1 or line == -1:
            if start != -1 and previous - start + 1 > COMMENT_LINES:
                comments.append(start)
            start = line
        previous = line
    docstrings: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and ast.get_docstring(node, clean=False) is not None
        ):
            doc = node.body[0]
            assert doc.end_lineno is not None
            if doc.end_lineno - doc.lineno + 1 > DOCSTRING_LINES:
                docstrings.append(doc.lineno)
    return comments, sorted(docstrings)


def problems(package: Path) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for path in sorted(package.glob("*.py")):
        seen.add(path.name)
        known = KNOWN.get(path.name, Counts(0))
        for what, lines, allowed in zip(
            ("comments of more than three lines", "docstrings of more than six lines"),
            long_blocks(path), known, strict=True,
        ):
            if len(lines) > allowed:
                which = ", ".join(str(line) for line in lines)
                found.append(
                    f"{path.name}: {len(lines)} {what}, {allowed} allowed (lines {which})")
            elif len(lines) < allowed:
                found.append(
                    f"{path.name}: {len(lines)} {what}, KNOWN says {allowed}; lower it")
    found.extend(
        f"KNOWN lists {name}, which does not exist any more"
        for name in sorted(set(KNOWN) - seen)
    )
    return found


def main() -> int:
    found = problems(PACKAGE)
    if not found:
        print("No new long comment.")
        return 0
    print("Long comments:\n")
    for line in found:
        print(f"  {line}")
    print(
        "\nSay in up to three lines why the code is as it is. A longer reason, or"
        "\none that holds elsewhere too, goes on a page of docs/development/, and"
        "\nthe comment points to it. For a count that went down, lower KNOWN."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
