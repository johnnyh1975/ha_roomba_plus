"""Reports what one generation branch does that the other does not.

WHY THIS EXISTS.

Twenty modules branch on ConnectionType.CLOUD_ONLY, and nearly all of
them return early from the Prime side. Anything added to the Classic
path afterwards is not inherited, and nothing flags it.

Five gaps of exactly that shape were found in a single session:

  - MissionTimerStore was not flushed on unload for Prime, so a reload
    could overwrite fresh state with a stale delayed write
  - long-term statistics were never backfilled for Prime
  - the maintenance reset recorded an hour meter of 0, making every
    interval since a reset read as the robot's entire lifetime
  - Platform.SELECT was added to LOCAL_PLATFORMS instead of
    PRIME_PLATFORMS, so working code was unreachable
  - Platform.BUTTON, the same mistake ten minutes later

Each was found by asking, by hand, "what does the other branch do here
that this one does not?". This asks it mechanically.

WHAT IT DOES NOT DO.

It does not decide whether a difference is a bug. Most are correct --
Prime has no MQTT stream, no pose data, no local connection, so plenty
of Classic-only calls are exactly right. It compares call sets and
requires that every difference be listed as deliberate.

The point is not to eliminate differences. It is to make an
UNEXAMINED difference impossible: a new Classic-only call either gets
an entry here, or the check fails.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "custom_components" / "roomba_plus"

#: Calls that appear on the Classic side of a branch and deliberately
#: not on the Prime side, keyed by "module.py::function".
#:
#: Every entry needs a reason. "Prime does not have this" is a reason;
#: "not needed" is not, because it is what somebody would write while
#: overlooking a real gap.
#:
#: An unlisted difference fails the check. That is the whole mechanism:
#: it forces a decision rather than allowing an omission.
#: One reason for the three calls of the Classic start's watch.
_SWALLOW_WATCH = (
    "The swallowed-command watch (4.5.2) reads the robot's local state "
    "20 s after the start. A Prime robot has none, and what a swallowed "
    "Prime start looks like is not recorded; the watch itself returns at "
    "once for Prime"
)

DELIBERATE: dict[str, dict[str, str]] = {
    "capabilities.py::_prime_pp_wet_lvl": {
        # Card I32: the wetness levels of a Prime run, from the thing
        # shadow. A Classic robot's pad wetness stays as it was; the
        # function is Prime's alone and says nothing on Classic.
        "getattr": "Prime only: a Classic robot has no ppWetLvl to read here",
        "of": "Prime only: a Classic robot has no ppWetLvl to read here",
        "get": "Prime only: a Classic robot has no ppWetLvl to read here",
        "isinstance": "Prime only: a Classic robot has no ppWetLvl to read here",
    },
    "services.py::_on_the_missions_map": {
        # I39: a Prime record holds region ids, a Classic one room names,
        # so only Classic has to look the ids up on the mission's map.
        "_classic_rooms_on_map": "a Prime record already holds the region ids",
    },
    "schedules.py::schedule_format": {
        # A Prime robot's schedules live in the cloud; only a Classic
        # robot keeps them in its reported state, under one of two keys.
        "roomba_reported_state": "a Prime schedule is no key of the robot's state",
        "schedule_key": "a Prime schedule is no key of the robot's state",
    },
    "vacuum.py::_start_mode": {
        # A Prime robot that only vacuums has no mode to choose; it is
        # started in vacuum so the start can carry its suction level
        # (4.8-13). Classic has no suction level to send.
        "_selected_cleaning_mode": "a vacuum-only Prime robot starts in vacuum to carry the suction level",
    },
    "services.py::reset_hours": {
        # Two meters for one number: Classic's lifetime hours from its
        # state, a Prime robot's runtime from its shadow, checked by
        # const.prime_runtime_hours.
        "lifetime_hours": "Prime reads prime_runtime_hours instead",
        "roomba_reported_state": "a Prime robot has no Classic state",
    },
    "capabilities.py::_map_tier": {
        "of": "a Prime robot always has lasting maps; there is nothing to read",
        # A Prime robot's maps live in the cloud and are always persistent;
        # the Classic tier is read from what the robot reports (4.7-4).
        "get": "Classic reads pmaps and cap.pose from its reported state; a Prime robot is SMART",
        "isinstance": "the same Classic read of the capability block",
    },
    "vacuum.py::_async_send_start": {
        # The same act on both generations, in each one's own command
        # (4.6.0). The Prime branch sends through roombapy-prime and
        # keeps its own record of the command there.
        "send_command": (
            "Classic sends over the local connection; Prime sends through "
            "_send_confirmed on its cloud robot in the branch above"
        ),
        "record_command": (
            "records the Classic payload for the diagnostics; the Prime "
            "whole-home start records its own room command"
        ),
        "classic_mode_start": (
            "the Classic app sends the mode with a bare start; the Prime "
            "app sends every room with it, which the branch above builds "
            "through PrimeRoomCleaning.clean_rooms (commands.prime_region_start)"
        ),
    },
    "vacuum.py::_dock_operation_in_progress": {
        # THE WHOLE METHOD IS PRIME-ONLY and returns early for Classic,
        # so the checker reads every call in it as Classic-only. Listing
        # them individually is the mechanism working as intended: it
        # forces the reason to be written down once rather than assumed.
        "from_json": "parses the Prime shadow; Classic has no such payload",
        "getattr": "reads Prime shadow attributes defensively",
        "get": "reads the Prime status coordinator's raw shadow dict",
        "next": "picks the refusal for what the Prime dock reports",
        "isinstance": (
            "DockState is an IntEnum on the model and a plain int on older "
            "payloads; both have to compare correctly"
        ),
        "_value": (
            "the whole method is Prime-only and returns early for Classic. "
            "Its rules come from the Prime app's own res/raw availability "
            "spec; the Classic app was not checked, so a Classic robot keeps "
            "every control it has rather than inheriting a rule from evidence "
            "that does not cover it"
        ),
    },
    "__init__.py::async_unload_entry": {
        "stop": "only a local robot is disconnected to sleep; Prime is reached through the cloud",
        "async_disconnect_or_timeout": (
            "closes the local MQTT connection. Prime disconnects its own "
            "PrimeRobot in its branch; there is no local socket to close"
        ),
        "close": (
            "ends the robot object of roombapy-prime. A Prime entry has no Home yet"
        ),
        "cancel": "cancels Classic-only background tasks",
        "append": "builds the Classic platform list",
        "_remove_switched_off_optional_entities": (
            "the Prime branch unloads PRIME_PLATFORMS, which already "
            "excludes CALENDAR when the option is off"
        ),
        "async_unload_platforms": (
            "both branches call it, with different platform lists -- the "
            "AST sees only the Classic call site"
        ),
    },
    "vacuum.py::async_start": {
        "async_know_state": "only a local robot is disconnected to sleep; Prime is reached through the cloud",
        "send_command": (
            "Classic speaks roombapy; Prime speaks roombapy-prime, whose "
            "verb is send_simple_command. Two libraries, not a gap. Was "
            "recorded as an async_add_executor_job difference until 4.2 "
            "made roombapy async -- the executor disappeared and the call "
            "underneath it became visible for the first time"
        ),
        "record_command": (
            "Classic records its mode start here (4.4.2). Prime's mode "
            "start goes through PrimeRoomCleaning.clean_rooms(), which "
            "records the region command itself; its bare start never "
            "recorded"
        ),
        "_mission_snapshot": _SWALLOW_WATCH,
        "_in_open_cycle": _SWALLOW_WATCH,
        "watch_for_swallowed_command": _SWALLOW_WATCH,
    },
    "vacuum.py::async_return_to_base": {
        "async_know_state": "only a local robot is disconnected to sleep; Prime is reached through the cloud",
        "send_command": (
            "Classic speaks roombapy; Prime speaks roombapy-prime, whose "
            "verb is send_simple_command. Two libraries, not a gap. Was "
            "recorded as an async_add_executor_job difference until 4.2 "
            "made roombapy async -- the executor disappeared and the call "
            "underneath it became visible for the first time"
        ),
        "async_pause": (
            "Classic needs an explicit pause before docking; the Prime "
            "dock command handles it"
        ),
        "range": "part of the Classic retry loop",
        "sleep": "part of the Classic retry loop",
    },
    "vacuum.py::_async_send_verb": {
        "send_command": (
            "Classic speaks roombapy; Prime speaks roombapy-prime, whose "
            "verb is send_simple_command. Two libraries, not a gap. Was "
            "recorded as an async_add_executor_job difference until 4.2 "
            "made roombapy async -- the executor disappeared and the call "
            "underneath it became visible for the first time"
        ),
    },
    "vacuum.py::_prime_cleaning_mode": {
        "of_prime": (
            "INVERTED BRANCH, as _prime_dock_activity below. Prime-only "
            "method with an early return for everything else, so the "
            "checker reads the Prime body as the Classic tail"
        ),
        "get": "the mode's word from a table, on the same Prime-only path",
    },

    "vacuum.py::_prime_dock_activity": {
        "DockState": (
            "INVERTED BRANCH. This method is Prime-only and returns early "
            "for everything else, so what the checker reads as 'the "
            "Classic tail' is the Prime body. Nothing here is missing "
            "from Classic -- Classic has no dock state to report"
        ),
        "get": (
            "reads the dock object out of the shadow, on the same "
            "Prime-only path as DockState above"
        ),
        "getattr": (
            "fetches runtime_data and the coordinator defensively, again "
            "on the Prime-only path"
        ),
    },
    "vacuum.py::activity": {
        "warning": "logs an unmapped Classic MQTT phase; Prime maps its own",
    },
    "device_tracker.py::_resolve_room": {
        "_resolve_smart_tier_room": "map_capability is NONE for Prime by design",
        "_resolve_ephemeral_tier_room": (
            "map_capability is NONE for Prime, so neither tier branch applies"
        ),
    },
    "device_tracker.py::_async_area_for": {
        "getattr": "reads cloud_coordinator.regions, which Prime has no equivalent for",
        "debug": "logs the Classic-side resolution failure",
    },
    "room_cleaning.py::async_get_room_cleaning_backend": {
        "ClassicRoomCleaning": "the branch exists to pick a backend per generation",
        "_classic_has_room_data": (
            "checks Classic cloud regions; the Prime branch has its own check"
        ),
    },
    "config_flow.py::async_step_settings": {
        "_robot_has_camera": (
            "decides whether to offer 'Fetch the obstacle review' (4.7, "
            "#271), read from the Classic camera SKUs; the review is a "
            "Classic REST call, no Prime robot reports one"
        ),
        "_robot_reports_no_pose": (
            "decides whether to offer 'Ask the robot for its position' "
            "(4.3), a Classic local request; a Prime robot's live map comes "
            "from the cloud stream and has nothing to ask"
        ),
        "All": "Classic's form has numeric fields with ranges; Prime's does not",
        "Coerce": (
            "part of the numeric map-scale field, which Prime has no use for"
        ),
        "Range": (
            "bounds the Classic map size field, absent from the Prime form"
        ),
        "float": (
            "coerces the Classic map scale, a rendering concept Prime lacks"
        ),
        "SelectorEntitySelector": "correlation entities are a Classic concept",
        "SelectSelector": (
            "the map turn (4.3.2): a Classic map's up is how the robot left "
            "the dock; a Prime map comes in the app's own orientation"
        ),
        "SelectSelectorConfig": "configures that map-turn picker",
        "str": "the map-turn picker's values are strings",
        "SelectorEntitySelectorConfig": (
            "configures the correlation-entity picker, a Classic-only feature"
        ),
        "getattr": (
            "reads the map capability: a Classic robot is offered wall "
            "thickness and door width (4.5.0) only with a map to draw them on"
        ),
        "items": (
            "walks the Classic form to put those two fields right after the "
            "map turn, a field the Prime form does not have"
        ),
    },
    "blocking_manager.py::_do_start": {
        "send_command": (
            "Classic speaks roombapy; Prime speaks roombapy-prime, whose "
            "verb is send_simple_command. Two libraries, not a gap"
        ),
        "async_call": "Classic-only service dispatch",
        "async_get": "Classic entity registry lookup",
        "async_get_entity_id": (
            "resolves a Classic entity for the blocking manager's own lookup"
        ),
        "info": (
            "logs the Classic start path; the Prime branch logs its own"
        ),
        "send_simple_command": (
            "Classic's own command path; Prime's locate button calls it "
            "from button_prime.py"
        ),
    },
}


def _calls_in(node: ast.AST) -> set[str]:
    """Function names called anywhere under a node.

    Attribute calls collapse to the attribute name -- `store.async_save`
    becomes `async_save`. Deliberate: the receiver differs between
    branches far more often than the operation does, and comparing
    `data.mission_timer_store.async_save` against
    `config_entry.runtime_data.mission_timer_store.async_save` would
    report a difference that is not one.
    """
    found: set[str] = set()
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        target = child.func
        if isinstance(target, ast.Name):
            found.add(target.id)
        elif isinstance(target, ast.Attribute):
            found.add(target.attr)
    return found


def _enclosing_function(tree: ast.AST, lineno: int) -> str | None:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.lineno <= lineno <= (node.end_lineno or node.lineno):
                return node.name
    return None


def _branch_bodies(tree: ast.AST) -> list[tuple[str, ast.If]]:
    """Every `if ... CLOUD_ONLY ...` statement, with its function name."""
    out: list[tuple[str, ast.If]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.If):
            continue
        try:
            test = ast.unparse(node.test)
        except Exception:  # noqa: BLE001
            continue
        if "CLOUD_ONLY" not in test:
            continue
        name = _enclosing_function(tree, node.lineno)
        if name:
            out.append((name, node))
    return out


def _classic_tail(function: ast.AST, branch: ast.If) -> set[str]:
    """Calls AFTER an early-returning Prime branch.

    This is the shape that produces the gaps: the Prime branch returns,
    and everything below it is Classic-only by accident rather than by
    decision.
    """
    end = branch.end_lineno or branch.lineno
    tail: set[str] = set()
    for node in ast.walk(function):
        if not isinstance(node, ast.Call):
            continue
        if node.lineno <= end:
            continue
        target = node.func
        if isinstance(target, ast.Name):
            tail.add(target.id)
        elif isinstance(target, ast.Attribute):
            tail.add(target.attr)
    return tail


def _returns_early(branch: ast.If) -> bool:
    return any(isinstance(n, ast.Return) for n in ast.walk(branch))


#: Functions where a difference is the POINT, not a risk.
#:
#: A platform's async_setup_entry exists to create different entities per
#: generation -- reporting that Classic creates a sensor Prime does not
#: is noise, and 89 of the first run's 141 findings were exactly that.
#:
#: What remains are the functions where both generations should do the
#: SAME housekeeping and one of them quietly does not: unload, teardown,
#: migration, diagnostics. Every gap found by hand in this project lived
#: in one of those.
#:
#: Matched as a suffix so `async_setup_entry` covers every platform.
_DIFFERENCE_IS_EXPECTED: tuple[str, ...] = (
    "async_setup_entry",
    "async_get_config_entry_diagnostics",
    # Same function, renamed when a credential sweep was wrapped around
    # it. A diagnostics builder exists to report each generation
    # differently -- that IS the difference.
    "_build_diagnostics",
    # THE CLOUD-ONLY BRANCH DELEGATES RATHER THAN SENDING. It calls
    # `roomba_plus.clean_room`, which records the outgoing command at
    # its own send site; the direct branches send and record here.
    # Recording in both would count one command twice and make the
    # record less trustworthy than no record at all.
    "_do_start",
)


def _difference_expected(func_name: str) -> bool:
    return any(func_name.endswith(suffix) for suffix in _DIFFERENCE_IS_EXPECTED)


def main() -> int:
    findings: list[str] = []
    checked = 0
    skipped = 0

    for path in sorted(PACKAGE.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "CLOUD_ONLY" not in source:
            continue
        tree = ast.parse(source)

        for func_name, branch in _branch_bodies(tree):
            if _difference_expected(func_name):
                skipped += 1
                continue

            if not _returns_early(branch):
                # No early return means both paths continue into the
                # same tail -- nothing can be silently skipped.
                continue

            function = next(
                (
                    n
                    for n in ast.walk(tree)
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and n.name == func_name
                ),
                None,
            )
            if function is None:
                continue

            checked += 1
            key = f"{path.name}::{func_name}"
            prime_calls = _calls_in(branch)
            classic_only = _classic_tail(function, branch) - prime_calls
            allowed = set(DELIBERATE.get(key, {}))

            for call in sorted(classic_only - allowed):
                findings.append(f"  {key}\n      Classic calls {call!r}, Prime does not")

    print(
        f"Checked {checked} early-returning CLOUD_ONLY branch(es); "
        f"skipped {skipped} where a difference is the point."
    )

    if not findings:
        print("OK: every generation difference is listed as deliberate.")
        return 0

    print(f"\n{len(findings)} unexamined difference(s):\n")
    print("\n".join(findings))
    print(
        "\nEach of these is either a real gap or a deliberate difference.\n"
        "Add deliberate ones to DELIBERATE in this script WITH A REASON.\n"
        "\n"
        "This check exists because five gaps of exactly this shape shipped\n"
        "in one session -- an unflushed store, a missing statistics\n"
        "backfill, an hour meter reading zero, and twice a platform added\n"
        "to the wrong list."
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
