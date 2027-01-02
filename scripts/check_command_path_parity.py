"""Reports what one room-cleaning command path does that another does not.

WHY THIS EXISTS.

There are four ways to tell a robot to clean a region:

    PrimeRoomCleaning.clean_rooms       service, Prime
    PrimeRoomCleaning.clean_segments    button/selector, Prime
    ClassicRoomCleaning.clean_rooms     service, Classic
    ClassicRoomCleaning.clean_segments  button/selector, Classic

They grew from two directions. The segment pair came from Home
Assistant's vacuum platform, where the user picks from a list we built;
the room pair is this project's own service, where the user types a
name. The name-resolution difference is genuine. Everything else --
which map a region is on, whether a zone must be sent differently,
whether the robot is even on that floor -- is the same question asked
four times.

Nothing kept the four answers in step, and they drifted:

  - the wrong-floor warning was added to two paths, then a third, and
    was missing from the fourth until somebody asked
  - the zone prefix was handled in three of four; `clean_zone` carried
    the mirror-image fault for a release
  - the capability filter reached the dropdown but not a service call
  - Classic `clean_rooms` was recorded here as carrying zones "a
    different way" -- through the type it notes while reading the room
    list. True for `clean_room`, which reads the list; `clean_zone`
    sends `zid_`-marked ids and does not, and on Classic it never worked
    (@Hardy-196, 4.2.19). The entry that excused the absence went with
    the fix.

Each was found by hand, one at a time. This script asks the question
once.

WHAT IT IS NOT. It does not require all four to do the same thing --
some absences are correct, and those are recorded below with the reason.
It fails only on an absence nobody has written down.

ONE BUILDER (4.7-5). Since 4.7.0b4 every start and region payload is
built in `commands.py`. The second half of this check fails on a payload
built anywhere else: a `RoutineCommand(...)`, a dict literal with a
`"region_id"` key, a `send_command("start", {...})` with a literal
payload, or a `send_simple_command(...)` outside the places that check
the broker's acknowledgement. BUILD_ACCEPTED lists the exceptions with
the reason.
"""

from __future__ import annotations

import ast
from pathlib import Path

#: Concern -> the marker that shows a path addresses it.
CONCERNS: dict[str, str] = {
    "wrong-floor warning": "where_the_robot_is()",
    "zone prefix": "ZID_PREFIX",
    "map-updating guard": "_raise_if_map_updating",
}

#: (concern, path) pairs that are absent ON PURPOSE, with the reason.
#: Anything not listed here and not present is reported.
ACCEPTED: dict[tuple[str, str], str] = {
    ("wrong-floor warning", "Prime.clean_segments"):
        "delegates to Prime.clean_rooms, which carries it",
    ("map-updating guard", "Prime.clean_segments"):
        "delegates to Prime.clean_rooms, which carries it",
    ("zone prefix", "Prime.clean_segments"):
        "decodes through Prime._room_id_for_segment, which keeps it and "
        "which zones_by_name shares",
    ("map-updating guard", "Classic.clean_segments"):
        "the Classic guard lives in the send path shared with "
        "clean_rooms rather than at the entry point",
}


def _method_sources() -> dict[str, str]:
    """The four command paths, read from source rather than imported.

    IMPORTING WOULD NEED THE ROBOT LIBRARIES. This guard runs in the
    Stage 0 job, which installs nothing -- it exists to catch shape
    problems before anything heavier runs. An `import` here made it
    fail with `No module named 'roombapy'`, which is a broken guard
    rather than a finding.

    `check_generation_parity.py` next door reads the tree with `ast`
    for the same reason.
    """
    tree = ast.parse(
        Path("custom_components/roomba_plus/room_cleaning.py").read_text(
            encoding="utf-8"
        )
    )
    wanted = {
        "PrimeRoomCleaning": "Prime",
        "ClassicRoomCleaning": "Classic",
    }
    out: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name not in wanted:
            continue
        for item in node.body:
            if (
                isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
                and item.name in ("clean_rooms", "clean_segments")
            ):
                out[f"{wanted[node.name]}.{item.name}"] = ast.unparse(item)
    return out


#: (module::function, rule) -> why building or sending there is right.
BUILD_ACCEPTED: dict[tuple[str, str], str] = {
    ("vacuum.py::IRobotVacuum._build_region_command", "region dict"):
        "normalises a caller's own send_command regions (a bare id becomes "
        "a room); map and version go through refresh_command_version",
    ("vacuum.py::IRobotVacuum._classic_skip_command", "region dict"):
        "the skip resends the plan minus the current room; its own rules "
        "and field evidence (KONZEPT_4_7_BEFEHLSBAU, section 7)",
    ("prime_schedule_services.py::_resolve_rooms", "region dict"):
        "regions of a schedule, saved through create_schedules; the robot "
        "starts it, Roomba+ sends no start",
    ("prime_commands.py::_send_confirmed", "send_simple_command"):
        "the Prime send point: checks the broker's acknowledgement",
    ("services.py::_room_as_recorded", "region dict"):
        "a lookup key for CommandRegionNames, never sent: the name a "
        "mission record has for the region (C11)",
    ("services.py::_async_smart_start_now", "send_simple_command"):
        "inside async_send_watched; raise_if_not_delivered checks the result",
    ("services.py::_send_simple", "send_simple_command"):
        "for auto_clean_dirty_rooms, inside async_send_watched; raise_if_not_delivered checks the result",
    ("blocking_manager.py::BlockingManager._do_start", "send_simple_command"):
        "a timer start: a missing acknowledgement is logged, not raised",
    ("vacuum.py::IRobotVacuum._async_send_skip", "send_simple_command"):
        "the skip records the broker's answer in its own field evidence",
}


def _qualname(stack: list[str]) -> str:
    return ".".join(stack)


def building_outside_commands(
    root: Path = Path("custom_components/roomba_plus"),
) -> list[str]:
    """Payload building or unchecked sending outside commands.py."""
    findings: list[str] = []
    seen: set[tuple[str, str]] = set()
    for path in sorted(root.glob("*.py")):
        if path.name == "commands.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))

        def visit(node: ast.AST, stack: list[str]) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    visit(child, [*stack, child.name])
                    continue
                rule = None
                if isinstance(child, ast.Call):
                    func = child.func
                    name = func.id if isinstance(func, ast.Name) else (
                        func.attr if isinstance(func, ast.Attribute) else ""
                    )
                    if name == "RoutineCommand":
                        rule = "RoutineCommand"
                    elif name == "send_simple_command":
                        rule = "send_simple_command"
                    elif (
                        name == "send_command"
                        and len(child.args) >= 2
                        and isinstance(child.args[0], ast.Constant)
                        and child.args[0].value == "start"
                        and isinstance(child.args[1], ast.Dict)
                    ):
                        rule = "start payload"
                elif isinstance(child, ast.Dict) and {"region_id", "type"} <= {
                    k.value for k in child.keys if isinstance(k, ast.Constant)
                }:
                    # The command shape: an id AND its type. Attribute
                    # dicts that name a region for the UI carry no type.
                    rule = "region dict"
                if rule is not None:
                    key = (f"{path.name}::{_qualname(stack)}", rule)
                    seen.add(key)
                    if key not in BUILD_ACCEPTED:
                        findings.append(
                            f"  {key[0]}:{child.lineno}: {rule} built outside commands.py"
                        )
                visit(child, stack)

        visit(tree, [])
    stale = [
        f"  {where}: {rule} is listed in BUILD_ACCEPTED but no longer there"
        for where, rule in BUILD_ACCEPTED
        if (where, rule) not in seen
    ]
    return findings + stale


def main() -> int:
    sources = _method_sources()
    built = building_outside_commands()
    if built:
        print(f"\n{len(built)} command payload(s) outside the builder:\n")
        print("\n".join(built))
        print(
            "\nBuild it in commands.py, or record in BUILD_ACCEPTED why it\n"
            "belongs where it is (4.7-5: a path that builds its own payload\n"
            "misses the next rule that changes).\n"
        )
        return 1

    missing_paths = [
        name
        for name in (
            "Prime.clean_rooms", "Prime.clean_segments",
            "Classic.clean_rooms", "Classic.clean_segments",
        )
        if name not in sources
    ]
    if missing_paths:
        print(
            "Could not find these command paths in room_cleaning.py: "
            + ", ".join(missing_paths)
            + "\nEither they were renamed or moved -- update this guard."
        )
        return 1

    findings: list[str] = []
    for concern, marker in CONCERNS.items():
        for name, source in sources.items():
            if marker in source:
                continue
            reason = ACCEPTED.get((concern, name))
            if reason is None:
                findings.append(
                    f"  {name} does not address '{concern}' "
                    f"(looked for {marker!r})"
                )

    stale = [
        f"  {name} addresses '{concern}' but is listed as accepted absence"
        for (concern, name), _ in ACCEPTED.items()
        if CONCERNS.get(concern, "\0") in sources.get(name, "")
    ]

    if not findings and not stale:
        print(
            f"OK: {len(CONCERNS)} concern(s) across {len(sources)} command "
            f"paths, {len(ACCEPTED)} documented absence(s); every payload "
            f"built in commands.py ({len(BUILD_ACCEPTED)} listed exception(s))."
        )
        return 0

    if findings:
        print(f"\n{len(findings)} unexamined gap(s):\n")
        print("\n".join(findings))
    if stale:
        print(f"\n{len(stale)} stale entry(ies) in ACCEPTED:\n")
        print("\n".join(stale))
    print(
        "\nEither add the concern to that path, or record why it does not\n"
        "belong there in ACCEPTED above. A gap nobody has written down is\n"
        "how the wrong-floor warning went missing from one path for a\n"
        "release.\n"
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
