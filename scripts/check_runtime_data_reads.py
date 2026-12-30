"""The integration's runtime data is read by its fields, not by `getattr`.

WHY.

`no_contact` shipped and could not fire on a single Prime robot: it read
`getattr(coordinator, "last_message_ts", None)`, a name nothing has.
`getattr` with a default returns that default for a name that does not
exist, so a misspelt or removed field is an empty value, not an error.
Read as `data.last_mqtt_message_ts`, mypy refuses it (#352).

`RoombaData` declares every field with a type and a default, so there is
nothing for `getattr` to be careful about. Whether the entry is set up is
the one open question, and `reported_state.loaded_data(entry)` answers it:
it returns the data or None, and mypy asks for the None to be handled.

WHAT COUNTS.

`getattr(<runtime data>, ...)`, where the first argument is
`loaded_data(...)`, `<entry>.runtime_data`, or a variable the package uses
for it (`_NAMES`), and `getattr(<entry>, "runtime_data", ...)`, which is
`loaded_data()`.

A RATCHET. `KNOWN` holds the reads left, all with a name that comes from
a table and is not known here. A module may only go down.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "custom_components" / "roomba_plus"

#: What the package calls the runtime data in a variable or attribute.
_NAMES = {"runtime_data", "data", "_data", "runtime", "_runtime"}

#: Reads each module still has. Lower a number when you replace one; a
#: module at zero leaves the table.
KNOWN: dict[str, int] = {
    "models.py": 1,  # prime_names_for_history: two name tables in turn
    "prime_start_choice.py": 1,  # _standing_pick: the pick by its field name
    "reported_state.py": 1,  # loaded_data() itself
    "services.py": 1,  # restore_backup: the stores in _BACKUP_STORES
}


def _is_runtime_data(node: ast.expr) -> bool:
    if isinstance(node, ast.Call):
        return isinstance(node.func, ast.Name) and node.func.id == "loaded_data"
    if isinstance(node, ast.Name):
        return node.id in _NAMES
    return isinstance(node, ast.Attribute) and node.attr in _NAMES


def guarded_reads(path: Path) -> list[int]:
    """Line numbers of the `getattr` reads of runtime data in a module."""
    return sorted(
        node.lineno
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) >= 2
        and (
            _is_runtime_data(node.args[0])
            or (isinstance(node.args[1], ast.Constant) and node.args[1].value == "runtime_data")
        )
    )


def problems(package: Path) -> list[str]:
    found: list[str] = []
    modules = {path.name: path for path in package.glob("*.py")}
    for name, path in sorted(modules.items()):
        lines = guarded_reads(path)
        allowed = KNOWN.get(name, 0)
        if len(lines) > allowed:
            where = ", ".join(str(n) for n in lines)
            found.append(f"{name}: {len(lines)} (lines {where}), {allowed} allowed")
        elif len(lines) < allowed:
            found.append(f"{name}: {len(lines)}, KNOWN says {allowed}; lower it")
    found.extend(
        f"KNOWN lists {name}, which does not exist any more"
        for name in sorted(set(KNOWN) - set(modules))
    )
    return found


def main() -> int:
    found = problems(PACKAGE)
    if not found:
        print("Runtime data is read by its fields.")
        return 0
    print("Runtime data read with getattr:\n")
    for line in found:
        print(f"  {line}")
    print(
        "\nRead the field: `data.mission_store`. Where the entry may not be set"
        "\nup, `data = loaded_data(entry)` gives the data or None. With getattr"
        "\na name that does not exist is an empty value, and mypy cannot tell."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
