"""No new large function, and none of the known ones comes back.

WHY.

The criticism in #352 named functions of several hundred lines: a reader
has to hold all of one in mind to change a part of it. 4.9.4 split the
largest. This keeps the rest from growing in number again.

A RATCHET, NOT A CLEAN-UP, like check_silent_excepts.py. Each module
keeps the count it has in `KNOWN`; it may only go down.

WHAT COUNTS. The lines of a function that hold code. Blank lines,
comments and the docstring do not count, so an explanation never has to
go to pass this check. A function inside another counts for both.
"""

from __future__ import annotations

import ast
import io
import tokenize
from pathlib import Path
from typing import NamedTuple

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "custom_components" / "roomba_plus"

#: From this many code lines on a function is large, or very large.
LARGE = 100
VERY_LARGE = 200


class Counts(NamedTuple):
    """How many large functions a module has; the very large count in both."""

    large: int
    very_large: int = 0


#: What each module still has. Lower a number when you split one; a
#: module without a large function leaves the table.
#: `migrations.py` stays: a step per version, read one after the other.
KNOWN: dict[str, Counts] = {
    "__init__.py": Counts(4, 1),
    "api_views.py": Counts(1, 1),
    "button.py": Counts(1),
    "callbacks.py": Counts(3),
    "cloud_coordinator.py": Counts(2),
    "config_flow.py": Counts(1, 1),
    "device_trigger.py": Counts(1, 1),
    "grid_store.py": Counts(1),
    "image.py": Counts(2),
    "image_prime.py": Counts(1),
    "logbook.py": Counts(1),
    "migrations.py": Counts(1, 1),
    "mission_end.py": Counts(1),
    "mission_store.py": Counts(1),
    "prime_mission_sync.py": Counts(2),
    "prime_room_map.py": Counts(1),
    "prime_schedule_services.py": Counts(1),
    "repairs.py": Counts(1),
    "room_cleaning.py": Counts(4),
    "select.py": Counts(1),
    "sensor.py": Counts(1, 1),
    "sensor_rooms.py": Counts(2),
    "services.py": Counts(4, 1),
    "vacuum.py": Counts(1),
}

_NO_CODE = {
    tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
    tokenize.DEDENT, tokenize.ENCODING, tokenize.ENDMARKER,
}


def function_sizes(path: Path) -> dict[str, int]:
    """The code lines of each function, by "line name"."""
    source = path.read_text(encoding="utf-8")
    code: set[int] = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type not in _NO_CODE:
            code.update(range(token.start[0], token.end[0] + 1))
    sizes: dict[str, int] = {}
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        assert node.end_lineno is not None
        lines = code & set(range(node.lineno, node.end_lineno + 1))
        if ast.get_docstring(node, clean=False) is not None:
            doc = node.body[0]
            assert doc.end_lineno is not None
            lines -= set(range(doc.lineno, doc.end_lineno + 1))
        sizes[f"{node.lineno} {node.name}"] = len(lines)
    return sizes


def problems(package: Path) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for path in sorted(package.glob("*.py")):
        seen.add(path.name)
        sizes = function_sizes(path)
        allowed = KNOWN.get(path.name, Counts(0))
        for limit, known in ((LARGE, allowed.large), (VERY_LARGE, allowed.very_large)):
            over = {name: size for name, size in sizes.items() if size >= limit}
            if len(over) > known:
                which = ", ".join(f"line {name}: {size}" for name, size in over.items())
                found.append(
                    f"{path.name}: {len(over)} functions of {limit} code lines "
                    f"or more ({which}), {known} allowed"
                )
            elif len(over) < known:
                found.append(
                    f"{path.name}: {len(over)} functions of {limit} code lines "
                    f"or more, KNOWN says {known}; lower it"
                )
    found.extend(
        f"KNOWN lists {name}, which does not exist any more"
        for name in sorted(set(KNOWN) - seen)
    )
    return found


def main() -> int:
    found = problems(PACKAGE)
    if not found:
        print("No new large function.")
        return 0
    print("Large functions:\n")
    for line in found:
        print(f"  {line}")
    print(
        "\nGive a part that has a purpose of its own a function with a name"
        "\nthat says it. Comments and docstrings do not count, so do not cut"
        "\nthose. For a count that went down, lower KNOWN."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
