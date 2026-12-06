"""What a robot can do is asked of capabilities.py, not decided again.

WHY (4.7-4, guideline 7). The largest class of field fixes since 4.5.1
was one decision made at several places from different signals: `is_mop`
asked where `is_braava` was meant ("the fourteenth site of the same
mistake"), the Clean Base found at a plain dock, the conditions for
`vacuum.clean_area` written three times. Since 4.7.0b3 one module
decides (`capabilities.compute`), and code asks it.

TWO RULES.

1. The robot predicates -- `is_braava`, `is_mop`, `has_clean_base`,
   `has_smart_map`, `has_carpet_boost`, `has_pose` -- are called only by
   `capabilities.py` (and `const.py`, where they live). Everything else
   reads `capabilities.of(entry)` or `capabilities.of_state(state)`.
   No allowance: the count outside is zero.

2. A RATCHET for the generation branches that are not `connection_type`:
   `prime_robot is None` / `is not None` (also through `getattr`),
   `roomba is None` / `is not None`, and reading an SKU's letters
   (`sku[...]`, `sku.startswith`). Each module keeps the count it has in
   `KNOWN` (28.11.); it may only go down (guideline 10). Some of these
   are not generation questions at all -- "is the robot object there to
   send to" -- and stay; the count makes a new one a decision someone
   took on purpose.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "custom_components" / "roomba_plus"

PREDICATES = frozenset({
    "is_braava", "is_mop", "has_clean_base", "has_smart_map", "has_carpet_boost", "has_pose",
})
#: Where the predicates may be called: where they live, and the one reader.
PREDICATE_HOMES = frozenset({"capabilities.py", "const.py"})
#: Where reading an SKU's letters is the point.
SKU_HOMES = frozenset({"capabilities.py", "const.py"})

#: Generation branches each module still has (28.11.). Lower a number when
#: you replace one with `capabilities.of(entry).generation`; a module at
#: zero leaves the table.
KNOWN: dict[str, int] = {
    "blocking_manager.py": 2,
    "care_guides.py": 2,
    "command_watch.py": 1,
    "config_flow.py": 4,
    "diagnostics.py": 2,
    "image.py": 1,
    "models.py": 1,
    "presence_manager.py": 2,
    "prime_coordinator.py": 1,
    "prime_schedule_services.py": 1,
    "repairs.py": 2,
    "room_cleaning.py": 3,
    "select_prime.py": 1,
    "sensor_rooms.py": 1,
    "services.py": 6,
    "vacuum.py": 4,
}


def _is_none(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and node.value is None


def _names_robot(node: ast.AST) -> bool:
    """`x.prime_robot`, `x.roomba`, `getattr(x, "prime_robot", ...)`."""
    if isinstance(node, ast.Attribute):
        return node.attr in ("prime_robot", "roomba", "_prime_robot")
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
            and node.func.id == "getattr" and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)):
        return node.args[1].value in ("prime_robot", "roomba")
    return False


def _is_sku(node: ast.AST) -> bool:
    if isinstance(node, ast.Name):
        return node.id in ("sku", "robot_sku", "raw_sku")
    return isinstance(node, ast.Attribute) and node.attr == "sku"


def scan(path: Path) -> tuple[list[int], list[int]]:
    """(lines calling a predicate, lines with a generation branch)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    predicates: list[int] = []
    branches: list[int] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            name = func.id if isinstance(func, ast.Name) else (
                func.attr if isinstance(func, ast.Attribute) else None
            )
            if name in PREDICATES:
                predicates.append(node.lineno)
            if (isinstance(func, ast.Attribute) and func.attr == "startswith"
                    and _is_sku(func.value) and path.name not in SKU_HOMES):
                branches.append(node.lineno)
        elif isinstance(node, ast.Compare):
            if (len(node.ops) == 1 and isinstance(node.ops[0], (ast.Is, ast.IsNot))
                    and _is_none(node.comparators[0]) and _names_robot(node.left)):
                branches.append(node.lineno)
        elif (isinstance(node, ast.Subscript) and _is_sku(node.value)
                and path.name not in SKU_HOMES):
            branches.append(node.lineno)
    return sorted(predicates), sorted(branches)


def problems(package: Path) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for path in sorted(package.glob("*.py")):
        predicates, branches = scan(path)
        if predicates and path.name not in PREDICATE_HOMES:
            found.append(
                f"{path.name}: robot predicate called on line(s) "
                f"{', '.join(map(str, predicates))}; ask capabilities instead"
            )
        allowed = KNOWN.get(path.name, 0)
        if branches or path.name in KNOWN:
            seen.add(path.name)
        if len(branches) > allowed:
            found.append(
                f"{path.name}: {len(branches)} generation branch(es) outside "
                f"connection_type (lines {', '.join(map(str, branches))}), {allowed} allowed"
            )
        elif len(branches) < allowed:
            found.append(f"{path.name}: {len(branches)} generation branch(es), "
                         f"KNOWN says {allowed}; lower it")
    found.extend(
        f"KNOWN lists {name}, which does not exist any more"
        for name in sorted(set(KNOWN) - seen)
    )
    return found


def main() -> int:
    found = problems(PACKAGE)
    if not found:
        print("Capabilities are asked, not decided again.")
        return 0
    print("Capability decisions outside capabilities.py:\n")
    for line in found:
        print(f"  {line}")
    print(
        "\nWhat a robot can do is decided once, in capabilities.compute()."
        "\nRead capabilities.of(entry) or capabilities.of_state(state); for"
        "\nthe generation, capabilities.of(entry).generation or connection_type."
        "\nA count that went down: lower KNOWN."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
