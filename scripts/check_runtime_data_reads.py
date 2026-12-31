"""Runtime data, stores and coordinators are read by their fields, not by
`getattr`.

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

THE STORES AND COORDINATORS IN IT (`_CLASSES`) are read the same way. They
sit in variables of any name, so what counts there is the name read:
`getattr(<anything>, "planned_rooms", ...)`, where one of these classes
has a `planned_rooms`. Some of these names exist elsewhere too (`data`
of a config entry, `mission_id` of a Prime report); such a read is in
`KNOWN_FIELDS` like any other.

AN OBJECT READS ITS OWN ATTRIBUTES DIRECTLY TOO. `getattr(self, "x", ...)`
is refused everywhere: set the attribute in the constructor. A name built
from a table (`f"{slot}_reset_hr"`) is fine, and so is a property of Home
Assistant that not every supported version has (`HOME_ASSISTANTS_OWN`).

A RATCHET. `KNOWN` and `KNOWN_FIELDS` hold the reads left. In `KNOWN` the
field's name comes from a table. A module may only go down.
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

#: Properties of Home Assistant's own entity classes that came after the
#: oldest version we support: there is no constructor of ours to set them in.
HOME_ASSISTANTS_OWN = {"last_seen_segments"}  # StateVacuumEntity, 2026.3

#: The stores and coordinators whose attributes are read by name.
_CLASSES = {
    "GeometryStore", "GridStore", "IrobotCloudCoordinator", "MaintenanceStore",
    "MapRenderer", "MissionArchive", "MissionStore", "MissionTimerStore",
    "MissionTrajectoryStore", "PrimeCoordinator", "PrimePartsCoordinator",
    "PrimeScheduleCoordinator", "PrimeStatusCoordinator", "RobotProfileStore",
    "RoomSegStore", "UmfAligner",
}

#: Reads of a name one of `_CLASSES` has, per module: of other objects
#: with the same name, and of `object` parameters.
KNOWN_FIELDS: dict[str, int] = {
    "capabilities.py": 2,
    "care_guides.py": 2,
    "entity_cleanup.py": 1,
    "image_prime.py": 7,
    "mission_end.py": 2,
    "position_room.py": 1,
    "prime_coordinator.py": 2,
    "prime_finished_rooms.py": 1,
    "prime_mission_sync.py": 3,
    "robot_on_map.py": 1,
    "room_layout.py": 2,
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


def own_fields(package: Path) -> set[str]:
    """Every method and attribute of the stores and coordinators."""
    names: set[str] = set()
    for path in package.glob("*.py"):
        for cls in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(cls, ast.ClassDef) or cls.name not in _CLASSES:
                continue
            for node in ast.walk(cls):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    names.add(node.name)
                elif (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.ctx, ast.Store)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "self"
                ):
                    names.add(node.attr)
    return names


def field_reads(path: Path, fields: set[str]) -> list[int]:
    """Line numbers of the `getattr` reads of one of these names."""
    return sorted(
        node.lineno
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) >= 2
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value in fields
    )


def self_reads(path: Path) -> list[int]:
    """Line numbers of `getattr(self, "<name>", ...)`."""
    return sorted(
        node.lineno
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "getattr"
        and len(node.args) >= 2
        and isinstance(node.args[0], ast.Name)
        and node.args[0].id == "self"
        and isinstance(node.args[1], ast.Constant)
        and node.args[1].value not in HOME_ASSISTANTS_OWN
    )


def problems(package: Path) -> list[str]:
    found: list[str] = []
    modules = {path.name: path for path in package.glob("*.py")}
    fields = own_fields(package)
    for name, path in sorted(modules.items()):
        found.extend(
            f"{name}:{line}: getattr(self, ...); set it in the constructor and read it directly"
            for line in self_reads(path)
        )
        for table, known, lines in (
            ("KNOWN", KNOWN, guarded_reads(path)),
            ("KNOWN_FIELDS", KNOWN_FIELDS, field_reads(path, fields)),
        ):
            allowed = known.get(name, 0)
            if len(lines) > allowed:
                where = ", ".join(str(n) for n in lines)
                found.append(f"{name}: {len(lines)} (lines {where}), {table} allows {allowed}")
            elif len(lines) < allowed:
                found.append(f"{name}: {len(lines)}, {table} says {allowed}; lower it")
    found.extend(
        f"a table lists {name}, which does not exist any more"
        for name in sorted((set(KNOWN) | set(KNOWN_FIELDS)) - set(modules))
    )
    return found


def main() -> int:
    found = problems(PACKAGE)
    if not found:
        print("Runtime data, stores and coordinators are read by their fields.")
        return 0
    print("Our own data read with getattr:\n")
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
