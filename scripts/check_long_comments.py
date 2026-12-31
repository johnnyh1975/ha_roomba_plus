"""No comment of more than three lines, no docstring of more than six, in the
integration and in its tests.

A longer reason, or one that holds in several places, belongs on a page of
docs/development/, where it stands once and is found
(docs/development/README.md#what-goes-where). Short comments are welcome: this
check does not count them.
"""

from __future__ import annotations

import ast
import io
import tokenize
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "custom_components" / "roomba_plus"
TESTS = ROOT / "tests"

#: Up to this many lines are fine.
COMMENT_LINES = 3
DOCSTRING_LINES = 6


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
    return [
        f"{path.name}: {what} (lines {', '.join(str(line) for line in lines)})"
        for path in sorted(package.glob("*.py"))
        for what, lines in zip(
            ("comments of more than three lines", "docstrings of more than six lines"),
            long_blocks(path), strict=True,
        )
        if lines
    ]


def main() -> int:
    found = problems(PACKAGE) + problems(TESTS)
    if not found:
        print("No long comment.")
        return 0
    print("Long comments:\n")
    for line in found:
        print(f"  {line}")
    print(
        "\nSay in up to three lines why the code is as it is. A longer reason, or"
        "\none that holds elsewhere too, goes on a page of docs/development/, and"
        "\nthe comment points to it."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
