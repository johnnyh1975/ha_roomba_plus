"""Every `except Exception` says loudly what happened.

WHY.

A broad `except` catches the errors that belong to the operation and our
own mistakes alike. With a debug line it hid that the dock buttons read a
field no robot has, and a refresh that counted as good whatever came back.

THE RULE. Errors that belong to an operation are caught by name
(`expected_errors.py`). A handler for `Exception`, `BaseException` or
anything (bare `except:`) is for a border our own mistakes must not
cross, and it raises, logs as a warning or an error, calls
`log_unexpected`, or hands the exception on, as the diagnostics do.
`with suppress(Exception)` never passes.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "custom_components" / "roomba_plus"

#: Quiet ones with a reason; the count may only go down.
KNOWN: dict[str, int] = {
    # Closes a session that is broken already.
    "mqtt_session.py": 1,
}

_BROAD = {"Exception", "BaseException"}
_LOUD = {"warning", "error", "exception", "handleError"}
_QUIET = {"debug", "info"}


def _is_broad(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return True
    types = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return any(isinstance(t, ast.Name) and t.id in _BROAD for t in types)


def _is_silent(handler: ast.ExceptHandler) -> bool:
    """Neither raises, nor logs loudly, nor hands the exception on."""
    calls = [n for n in ast.walk(handler) if isinstance(n, ast.Call)]
    quiet = {
        id(part) for call in calls
        if isinstance(call.func, ast.Attribute) and call.func.attr in _QUIET
        for part in ast.walk(call)
    }
    for node in ast.walk(handler):
        if isinstance(node, ast.Raise):
            return False
        if isinstance(node, ast.Attribute) and node.attr in _LOUD:
            return False
        if isinstance(node, ast.Name) and node.id == "log_unexpected":
            return False
        if (
            handler.name and isinstance(node, ast.Name)
            and node.id == handler.name and id(node) not in quiet
        ):
            return False
    return True


def _suppresses_all(node: ast.With | ast.AsyncWith) -> bool:
    """`with suppress(Exception)` says even less."""
    return any(
        isinstance(call := item.context_expr, ast.Call)
        and ast.unparse(call.func).endswith("suppress")
        and any(isinstance(arg, ast.Name) and arg.id in _BROAD for arg in call.args)
        for item in node.items
    )


def silent_handlers(path: Path) -> list[int]:
    """Line numbers of the silent broad handlers in one module."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return sorted(
        node.lineno for node in ast.walk(tree)
        if (isinstance(node, ast.ExceptHandler) and _is_broad(node) and _is_silent(node))
        or (isinstance(node, (ast.With, ast.AsyncWith)) and _suppresses_all(node))
    )


def problems(package: Path) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for path in sorted(package.glob("*.py")):
        lines = silent_handlers(path)
        allowed = KNOWN.get(path.name, 0)
        if lines or path.name in KNOWN:
            seen.add(path.name)
        if len(lines) > allowed:
            where = ", ".join(str(n) for n in lines)
            found.append(
                f"{path.name}: {len(lines)} silent broad except (lines {where}), "
                f"{allowed} allowed"
            )
        elif len(lines) < allowed:
            found.append(
                f"{path.name}: {len(lines)} silent broad except, KNOWN says {allowed}; "
                "lower it"
            )
    found.extend(
        f"KNOWN lists {name}, which does not exist any more"
        for name in sorted(set(KNOWN) - seen)
    )
    return found


def main() -> int:
    found = problems(PACKAGE)
    if not found:
        print("No silent broad except.")
        return 0
    print("Silent broad except handlers:\n")
    for line in found:
        print(f"  {line}")
    print(
        "\nCatch the errors that belong to the operation by name"
        "\n(expected_errors.py). Where our own mistakes must not cross,"
        "\nkeep the broad except and call log_unexpected in it."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
