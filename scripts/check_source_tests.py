"""No new test that reads the integration's source instead of running it.

WHY.

A test that looks for a line in the source passes as long as the line is
there, whether or not it does anything, and fails when somebody renames a
variable. In the diagnostics and maintenance tests, 23 of 34 deliberate
faults were noticed by such tests only: with the behaviour broken and the
text intact, nothing would have failed (#352).

A RATCHET. Each test file keeps the count it has in `KNOWN`; it may only
go down. To take one away, set the case up and look at the result
(`tests/replay.py` runs a whole robot), or, for a rule about the whole
package, write it as a `scripts/check_*.py`.

WHAT COUNTS. A test that calls `inspect.getsource`, `getsourcelines` or
`ast.parse`, or reads the text of a `.py` file, itself or through a
helper, fixture or constant of its own file. Reading recordings,
translations and docs does not count.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"

#: These test the scripts, and scripts read source.
EXEMPT = {"test_guards_can_fail.py"}

#: Tests in each file that still read source. Lower a number when one goes;
#: a file at zero leaves the table.
KNOWN: dict[str, int] = {
    "test_area_resolver.py": 4,
    "test_availability.py": 2,
    "test_binary_sensor.py": 7,
    "test_build_reference.py": 1,
    "test_button.py": 2,
    "test_button_prime.py": 8,
    "test_calendar.py": 8,
    "test_callbacks.py": 20,
    "test_care_guides.py": 1,
    "test_cloud_account.py": 3,
    "test_cloud_coordinator.py": 8,
    "test_cloud_errors.py": 3,
    "test_cloud_maintenance_sync.py": 1,
    "test_config_flow.py": 9,
    "test_const.py": 5,
    "test_device_trigger.py": 9,
    "test_diagnostics.py": 1,
    "test_edge_cases.py": 1,
    "test_entity.py": 6,
    "test_form_placeholders.py": 2,
    "test_geometry_utils.py": 1,
    "test_image.py": 7,
    "test_image_prime.py": 6,
    "test_inactive_map_targeting.py": 13,
    "test_init.py": 14,
    "test_migrations.py": 4,
    "test_mission_recorder.py": 1,
    "test_mission_rules.py": 1,
    "test_mission_store.py": 4,
    "test_mission_timer_store.py": 2,
    "test_models.py": 6,
    "test_presence_manager.py": 1,
    "test_prime_coordinator.py": 5,
    "test_prime_mission_sync.py": 10,
    "test_prime_rest.py": 1,
    "test_prime_room_map.py": 18,
    "test_prime_schedule_services.py": 1,
    "test_prime_schedule_switch.py": 3,
    "test_prime_setup.py": 11,
    "test_quality_scale.py": 5,
    "test_repairs.py": 14,
    "test_repo_shape_guards.py": 15,
    "test_robot_profile_store.py": 1,
    "test_room_cleaning.py": 27,
    "test_select.py": 6,
    "test_select_prime.py": 15,
    "test_sensor.py": 2,
    "test_sensor_core.py": 8,
    "test_sensor_prime.py": 12,
    "test_sensor_rooms.py": 8,
    "test_services.py": 16,
    "test_stage0_guards.py": 17,
    "test_switch.py": 7,
    "test_todo.py": 2,
    "test_translations.py": 18,
    "test_vacuum.py": 14,
    "test_withheld_features.py": 2,
}

_READERS = {"getsource", "getsourcelines"}


def _called(node: ast.AST) -> set[str]:
    """The names of the functions called in `node`; `ast.parse` as such."""
    names: set[str] = set()
    for call in ast.walk(node):
        if not isinstance(call, ast.Call):
            continue
        func = call.func
        if isinstance(func, ast.Attribute):
            of = func.value.id if isinstance(func.value, ast.Name) else ""
            names.add("ast.parse" if (of, func.attr) == ("ast", "parse") else func.attr)
        elif isinstance(func, ast.Name):
            names.add(func.id)
    return names


def _reads_source(node: ast.AST) -> bool:
    called = _called(node)
    if called & _READERS or "ast.parse" in called:
        return True
    return bool(called & {"read_text", "open"}) and any(
        (isinstance(part, ast.Constant) and isinstance(part.value, str)
         and part.value.endswith(".py"))
        or (isinstance(part, ast.Attribute) and part.attr == "__file__")
        for part in ast.walk(node)
    )


def _mentions(node: ast.AST) -> set[str]:
    """Every name a function uses, its fixtures (arguments) included."""
    return (
        {part.id for part in ast.walk(node) if isinstance(part, ast.Name)}
        | {
            part.attr for part in ast.walk(node)
            if isinstance(part, ast.Attribute) and isinstance(part.value, ast.Name)
            and (part.value.id in {"self", "cls"} or part.value.id.startswith("Test"))
        }
        | {part.arg for part in ast.walk(node) if isinstance(part, ast.arg)}
    )


def source_tests(path: Path) -> list[int]:
    """Line numbers of the tests in one file that read source."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    functions = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    ]
    tests = [node for node in functions if node.name.startswith("test")]
    helpers: list[tuple[set[str], ast.AST]] = [
        ({node.name}, node) for node in functions if not node.name.startswith("test")
    ]
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef):
            helpers.extend(
                ({t.id for t in part.targets if isinstance(t, ast.Name)}, part.value)
                for part in node.body if isinstance(part, ast.Assign)
            )
    readers: set[str] = set()
    for names, node in helpers:
        if _reads_source(node):
            readers |= names
    while more := {
        name for names, node in helpers if _mentions(node) & readers for name in names
    } - readers:
        readers |= more
    return sorted(
        node.lineno for node in tests if _reads_source(node) or _mentions(node) & readers
    )


def problems(tests: Path) -> list[str]:
    found: list[str] = []
    counts = {
        path.name: source_tests(path)
        for path in sorted(tests.glob("test_*.py")) if path.name not in EXEMPT
    }
    for name in sorted(set(counts) | set(KNOWN)):
        lines, allowed = counts.get(name, []), KNOWN.get(name, 0)
        if len(lines) > allowed:
            where = ", ".join(str(n) for n in lines)
            found.append(f"{name}: {len(lines)} tests read source (lines {where}), {allowed} allowed")
        elif len(lines) < allowed:
            found.append(f"{name}: {len(lines)} tests read source, KNOWN says {allowed}; lower it")
    return found


def main() -> int:
    found = problems(TESTS)
    if not found:
        print(f"No new test that reads source ({sum(KNOWN.values())} left).")
        return 0
    print("Tests that read the source instead of running it:\n")
    for line in found:
        print(f"  {line}")
    print(
        "\nSuch a test passes with the behaviour broken and fails on a rename."
        "\nSet the case up and look at the result (tests/replay.py runs a whole"
        "\nrobot), write a rule about the whole package as scripts/check_*.py,"
        "\nor -- for a count that went down -- lower KNOWN."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
