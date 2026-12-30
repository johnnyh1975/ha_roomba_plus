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
    "__init__.py": Counts(56, 20),
    "api_views.py": Counts(17, 18),
    "area_resolver.py": Counts(1, 7),
    "availability.py": Counts(1, 2),
    "battery_wait.py": Counts(0, 1),
    "binary_sensor.py": Counts(18, 26),
    "blocking_manager.py": Counts(3, 2),
    "blueprint_install.py": Counts(0, 1),
    "button.py": Counts(21, 10),
    "button_prime.py": Counts(10, 11),
    "calendar.py": Counts(29, 24),
    "calendar_modes.py": Counts(1, 2),
    "callbacks.py": Counts(0, 5),
    "capabilities.py": Counts(3, 4),
    "care_guides.py": Counts(2, 3),
    "classic_schedule_actions.py": Counts(7, 6),
    "classic_schedule_write.py": Counts(5, 7),
    "cloud_account.py": Counts(1, 4),
    "cloud_catch_up.py": Counts(0, 2),
    "cloud_coordinator.py": Counts(19, 28),
    "cloud_errors.py": Counts(0, 3),
    "cloud_map_store.py": Counts(0, 1),
    "cloud_refresh.py": Counts(9, 9),
    "command_record.py": Counts(0, 2),
    "command_watch.py": Counts(1, 2),
    "commands.py": Counts(0, 3),
    "config_flow.py": Counts(37, 32),
    "const.py": Counts(94, 22),
    "correlation.py": Counts(0, 1),
    "debug_capture.py": Counts(0, 1),
    "device_tracker.py": Counts(23, 7),
    "device_trigger.py": Counts(8, 2),
    "diagnostics.py": Counts(70, 23),
    "dirt_threshold_manager.py": Counts(6, 7),
    "edt.py": Counts(0, 1),
    "entity.py": Counts(10, 11),
    "entity_cleanup.py": Counts(0, 5),
    "error_translations.py": Counts(0, 1),
    "estimate_quality.py": Counts(0, 1),
    "event.py": Counts(2, 3),
    "favorites.py": Counts(2, 3),
    "freeze_snapshot_store.py": Counts(0, 1),
    "geometry_store.py": Counts(0, 1),
    "geometry_utils.py": Counts(0, 3),
    "grid_store.py": Counts(0, 2),
    "image.py": Counts(100, 43),
    "legacy_zone_migration.py": Counts(0, 1),
    "local_password.py": Counts(0, 1),
    "log_ring.py": Counts(0, 1),
    "logbook.py": Counts(1, 1),
    "maintenance_model.py": Counts(6, 6),
    "maintenance_store.py": Counts(18, 17),
    "merge.py": Counts(0, 1),
    "migrations.py": Counts(22, 3),
    "mission_archive.py": Counts(0, 1),
    "mission_battery.py": Counts(0, 1),
    "mission_counters.py": Counts(0, 1),
    "mission_end.py": Counts(0, 2),
    "mission_estimate.py": Counts(0, 1),
    "mission_flow.py": Counts(0, 2),
    "mission_map.py": Counts(0, 2),
    "mission_record.py": Counts(0, 1),
    "mission_recorder.py": Counts(0, 1),
    "mission_request.py": Counts(0, 1),
    "mission_result.py": Counts(0, 1),
    "mission_rules.py": Counts(0, 1),
    "mission_started.py": Counts(0, 1),
    "mission_statistics.py": Counts(0, 2),
    "mission_store.py": Counts(0, 15),
    "mission_timeline.py": Counts(0, 3),
    "mission_timer_store.py": Counts(0, 1),
    "mission_trajectory_store.py": Counts(0, 1),
    "models.py": Counts(31, 7),
    "mqtt_session.py": Counts(0, 4),
    "naming_map.py": Counts(0, 1),
    "obstacle_review.py": Counts(0, 1),
    "parts_catalog.py": Counts(0, 2),
    "pause_timeout.py": Counts(0, 1),
    "peaks.py": Counts(0, 1),
    "position_room.py": Counts(0, 2),
    "presence_manager.py": Counts(11, 6),
    "prime_commands.py": Counts(0, 2),
    "prime_coordinator.py": Counts(32, 38),
    "prime_dirt.py": Counts(1, 5),
    "prime_favorites.py": Counts(1, 5),
    "prime_finished_rooms.py": Counts(0, 1),
    "prime_mission_archive.py": Counts(0, 1),
    "prime_mission_sync.py": Counts(0, 3),
    "prime_parts.py": Counts(2, 5),
    "prime_rest.py": Counts(0, 2),
    "prime_schedule_services.py": Counts(13, 11),
    "prime_schedule_switch.py": Counts(15, 13),
    "prime_start_choice.py": Counts(1, 1),
    "redaction.py": Counts(3, 1),
    "repairs.py": Counts(24, 22),
    "reported_state.py": Counts(0, 3),
    "robot_log.py": Counts(0, 1),
    "robot_on_map.py": Counts(0, 2),
    "robot_profile_store.py": Counts(24, 21),
    "room_cleaning.py": Counts(0, 3),
    "room_dirt.py": Counts(0, 1),
    "room_plan.py": Counts(0, 1),
    "room_seg_store.py": Counts(0, 4),
    "room_segmentation.py": Counts(0, 1),
    "room_times.py": Counts(0, 2),
    "schedule_ownership.py": Counts(0, 3),
    "schedule_parser.py": Counts(8, 8),
    "schedules.py": Counts(3, 5),
    "select.py": Counts(19, 7),
    "select_prime.py": Counts(28, 20),
    "sensor.py": Counts(21, 4),
    "sensor_areas.py": Counts(0, 1),
    "sensor_cloud.py": Counts(2, 9),
    "sensor_core.py": Counts(54, 3),
    "sensor_diagnostics.py": Counts(0, 7),
    "sensor_helpers.py": Counts(14, 24),
    "sensor_prime.py": Counts(35, 29),
    "sensor_prime_analytics.py": Counts(0, 1),
    "service_guard.py": Counts(1, 2),
    "services.py": Counts(58, 30),
    "setup_hints.py": Counts(0, 1),
    "smooth.py": Counts(0, 1),
    "structural_failures.py": Counts(1, 1),
    "stuck.py": Counts(0, 2),
    "switch.py": Counts(20, 15),
    "todo.py": Counts(0, 3),
    "travel_rooms.py": Counts(0, 1),
    "vacuum.py": Counts(45, 28),
    "watershed.py": Counts(0, 2),
    "withheld_features.py": Counts(0, 2),
    "zone_naming.py": Counts(0, 7),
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
