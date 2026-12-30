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
of more than twenty. A short comment is always welcome: this check does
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
DOCSTRING_LINES = 20


class Counts(NamedTuple):
    """How many long comments and long docstrings a module has."""

    comments: int
    docstrings: int = 0


#: What each module still has. Lower a number when you shorten one; a
#: module without a long comment or docstring leaves the table.
KNOWN: dict[str, Counts] = {
    "__init__.py": Counts(56, 1),
    "api_views.py": Counts(17, 2),
    "area_resolver.py": Counts(1, 1),
    "availability.py": Counts(1, 2),
    "battery_estimate.py": Counts(0, 1),
    "battery_wait.py": Counts(3),
    "binary_sensor.py": Counts(18, 6),
    "blocking_manager.py": Counts(3),
    "button.py": Counts(21, 1),
    "button_prime.py": Counts(10, 1),
    "calendar.py": Counts(29, 7),
    "calendar_modes.py": Counts(1, 1),
    "calendar_rooms.py": Counts(1, 1),
    "callbacks.py": Counts(60, 4),
    "capabilities.py": Counts(3, 1),
    "care_guides.py": Counts(2, 1),
    "classic_schedule_actions.py": Counts(7, 1),
    "classic_schedule_write.py": Counts(5, 1),
    "cloud_account.py": Counts(1, 1),
    "cloud_catch_up.py": Counts(9, 2),
    "cloud_coordinator.py": Counts(19, 3),
    "cloud_errors.py": Counts(0, 1),
    "cloud_map_store.py": Counts(0, 1),
    "cloud_refresh.py": Counts(9, 1),
    "command_record.py": Counts(0, 1),
    "command_watch.py": Counts(1, 1),
    "commands.py": Counts(2, 1),
    "config_flow.py": Counts(37, 4),
    "const.py": Counts(94, 6),
    "debug_capture.py": Counts(0, 1),
    "device_tracker.py": Counts(23, 2),
    "device_trigger.py": Counts(8, 1),
    "diagnostics.py": Counts(70, 1),
    "dirt_threshold_manager.py": Counts(6, 1),
    "entity.py": Counts(10, 2),
    "entity_cleanup.py": Counts(0, 1),
    "estimate_quality.py": Counts(0, 1),
    "event.py": Counts(2, 1),
    "favorites.py": Counts(2),
    "freeze_snapshot_store.py": Counts(0, 1),
    "geometry_store.py": Counts(3, 1),
    "grid_store.py": Counts(21, 3),
    "image.py": Counts(100, 5),
    "image_common.py": Counts(5),
    "image_prime.py": Counts(52, 3),
    "live_position.py": Counts(8, 1),
    "local_password.py": Counts(0, 1),
    "log_ring.py": Counts(0, 1),
    "logbook.py": Counts(1),
    "maintenance_model.py": Counts(6, 1),
    "maintenance_store.py": Counts(18, 2),
    "map_renderer.py": Counts(30, 4),
    "migrations.py": Counts(22, 1),
    "mission_archive.py": Counts(6, 3),
    "mission_battery.py": Counts(0, 1),
    "mission_flow.py": Counts(10),
    "mission_handoff.py": Counts(1),
    "mission_map.py": Counts(1, 1),
    "mission_queries.py": Counts(2),
    "mission_recorder.py": Counts(2, 1),
    "mission_request.py": Counts(2),
    "mission_result.py": Counts(0, 1),
    "mission_rules.py": Counts(0, 1),
    "mission_started.py": Counts(1, 1),
    "mission_store.py": Counts(30, 12),
    "mission_timer_store.py": Counts(9, 3),
    "mission_trajectory_store.py": Counts(1, 2),
    "models.py": Counts(31, 1),
    "mqtt_session.py": Counts(0, 1),
    "naming_map.py": Counts(0, 1),
    "obstacle_review.py": Counts(0, 1),
    "outline_store.py": Counts(2, 3),
    "parts_catalog.py": Counts(0, 1),
    "position_room.py": Counts(2, 1),
    "presence_manager.py": Counts(11, 1),
    "prime_coordinator.py": Counts(32, 16),
    "prime_dirt.py": Counts(2, 1),
    "prime_favorites.py": Counts(1, 1),
    "prime_finished_rooms.py": Counts(0, 1),
    "prime_mission_sync.py": Counts(21, 1),
    "prime_parts.py": Counts(2, 1),
    "prime_room_map.py": Counts(18, 2),
    "prime_schedule_services.py": Counts(13, 2),
    "prime_schedule_switch.py": Counts(15, 5),
    "prime_start_choice.py": Counts(1, 1),
    "redaction.py": Counts(3),
    "repairs.py": Counts(24, 8),
    "robot_profile_store.py": Counts(24, 4),
    "room_cleaning.py": Counts(82, 13),
    "room_layout.py": Counts(3, 1),
    "room_plan.py": Counts(10),
    "room_seg_store.py": Counts(18, 3),
    "room_segmentation.py": Counts(3, 1),
    "room_times.py": Counts(3, 1),
    "schedule_ownership.py": Counts(0, 1),
    "schedule_parser.py": Counts(8, 1),
    "schedules.py": Counts(3, 1),
    "segment_anchoring.py": Counts(2, 1),
    "select.py": Counts(19, 1),
    "select_prime.py": Counts(28, 3),
    "sensor.py": Counts(21, 1),
    "sensor_areas.py": Counts(0, 1),
    "sensor_cloud.py": Counts(2),
    "sensor_core.py": Counts(54),
    "sensor_diagnostics.py": Counts(0, 1),
    "sensor_helpers.py": Counts(14, 2),
    "sensor_prime.py": Counts(35, 7),
    "sensor_rooms.py": Counts(41, 5),
    "service_guard.py": Counts(1),
    "services.py": Counts(58, 3),
    "structural_failures.py": Counts(1, 1),
    "switch.py": Counts(20, 3),
    "todo.py": Counts(0, 1),
    "trajectory_segments.py": Counts(0, 1),
    "travel_rooms.py": Counts(0, 1),
    "umf_aligner.py": Counts(4),
    "vacuum.py": Counts(45, 3),
    "withheld_features.py": Counts(0, 1),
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
            ("comments of more than three lines", "docstrings of more than twenty lines"),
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
