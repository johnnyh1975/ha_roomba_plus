# Mutation testing

For contributors. The procedure follows aio-syslog-netflow's.

Line and branch coverage say which code the tests run, not whether they
would notice it being wrong. Mutation testing changes the code in small
ways (`<` to `<=`, `+ 1` to `+ 2`, `and` to `or`, a string to another
string) and runs the tests against each change. A change no test
notices, a *surviving mutant*, marks either a missing test or a change
that cannot alter behaviour (an *equivalent mutant*).

Roomba+ has two kinds:

- **The curated probe** (`scripts/mutation_probe.py`): one mutation per
  fixed bug, each with the tests that must catch it. It guards against
  regressions of known faults; every fix adds its mutation.
- **mutmut**: every mutation a tool can make in a module. It finds the
  faults nobody has reported yet. This page is about mutmut.

It runs by hand, not in CI: its result needs reading, not a pass/fail
gate. How much to run:

- **Before a release:** every module that changed since the last
  release, whole.
- **For a fix in between:** only the module it touched.
- **List every other module in `do_not_mutate`** for the run, and leave
  log messages, error texts and type casts out of the reading: they are
  nearly always equivalent.

## Which survivors get a test

A survivor is a hint, not an order. Since the review of the December
rounds:

- **Name the bug first.** A new test states, in its name or a line of
  its docstring, the realistic fault it catches: a wrong id, key,
  timeout, boundary, type or reason, or a leaked id. If there is none,
  the survivor is noted in the round's results with a one-line argument
  (equivalent, text only, debug only) and gets no test.
- **Facts, not prose.** Assert the exception's type and `reason`, and
  the one fact a message carries: the masked id present and the full id
  absent, the number, the key named. No `==` or anchored `match` on a
  whole message or log line. A warning users paste into issues is
  pinned by one stable fragment, in one test.
- **No defaults, no constants of our own.** A parameter's default, a
  cache's last second or a buffer's size is not a test case. Boundaries
  are tested where the limit is external or user-visible: a rate limit,
  the compression-bomb limit, token freshness.
- **Public path and fakes first.** Go through the public API, the
  fakes and `_play` with the recordings (AGENTS.md rule 11). A private
  helper only where no public input reaches the case, and never for a
  branch nothing reaches.
- **Extend, don't duplicate.** Look for a test of the behaviour and add
  a row to its table. A second test is no duplicate when the first
  reaches the code where mutmut cannot see it (through `runpy` or a
  subprocess), or checks within a tolerance what the second checks
  exactly: the recordings allow a recharge two minutes either way, and
  removing the exact test let a minute of 61 seconds through (X409).
- **Build in the test, not at collection.** A parametrize value that
  calls the code under test is computed while the tests are collected,
  before mutmut switches a mutant on; no test then sees that mutant
  (mutmut shows it as having no tests). Pass what builds it instead.
- **Nothing that cannot fail.** No real waits and no ordering by
  `sleep`: wait on a condition. A case about a time zone, locale or
  platform sets it. A kill rate quoted in the results is measured after
  the tests, not estimated.

## Running it

Run it on the current Home Assistant (the second CI version): the
supported minimum lacks parts of the API, `vacuum.Segment` among them,
and what reads them survives there whatever the code does.

```sh
pip install mutmut hypothesis
# For this round only, in pyproject.toml under [tool.mutmut]:
#   do_not_mutate = [every other module, e.g. "custom_components/roomba_plus/callbacks.py", ...]
#   pytest_add_cli_args_test_selection = [the tests that use the module]
mutmut run --max-children 2
mutmut results            # the survivors
mutmut show '<name>'      # what one changes
```

The tests that use a module are the ones that import or set it up:
`grep -l <module> tests/test_*.py`. Every entry setup reaches
`mission_flow.py`, so without the selection each of its mutants ran
thousands of tests.

**Only the changed lines of a large module.** mutmut copies the whole
function for every mutant; with `callbacks.py`, `diagnostics.py` or
`config_flow.py` in the round that made 300 MB of Python, and collecting
the tests alone took five minutes. Work in a copy of the repository and
append `# pragma: no mutate` to every line that did not change since the
last release. That mutates what is new and nothing else.

Settings are under `[tool.mutmut]` in `pyproject.toml`. Two things are
particular to this repository:

- `also_copy` names the files the repository checks among the tests
  read (scripts, docs, release notes); mutmut copies only code and tests
  by itself.
- Tests that read the integration's source text are left out with
  `--ignore` or `--deselect`, because mutmut rewrites that text: the
  curated probe's own check (`tests/test_guards_can_fail.py`), the
  translation checks that find keys in raises (`tests/test_translations.py`)
  and a scan for callers of the map version resolver. To find more, run
  the round's tests once inside `mutants/` before any mutant: every
  failure there is such a test. A file named in the round's test
  selection is collected even when `--ignore` names it: leave it out of
  the selection too.
- A Hypothesis property written as a method of a test class fails
  mutmut's double run with "differing executors"; properties are module
  level functions.

mutmut 3 picks the tests to run per mutant from its own statistics and
has reported mutants as surviving that the full suite kills. Recheck
every survivor against the full suite before acting on it:

```sh
cd mutants && MUTANT_UNDER_TEST='<name>' python -m pytest -q -x -p no:cacheprovider tests
```

Exit code 1 (or a timeout) means the mutant is killed after all.

A survivor that is a real gap gets a test; one that is equivalent gets
a row in the table of its round below, with the reason no test can tell.

## Results

Rounds are listed newest first.

### The code changed since 4.9.1b1 (27 December 2026, for 4.9.1)

The changed lines of 29 modules, up to 4.9.1b10; eight more with fewer than
ten changed lines each were left out. 2672 mutants, run on the tests that reach each
function: 2209 killed, 37 more by the tests added then. None of the
survivors showed a fault in the code. Each new test names one a user
would meet:

- the three hours between two cleanings on a day counted without the
  minutes;
- a zone stored for a map that is not the active one sent as the room of
  its number;
- `roomba_plus_room_completed` on Prime with no area, or another map's;
- the rooms in a mission's details named by another map;
- a room that was only assumed read back after a restart as seen.

426 survive:

| Survivors | Why no test |
|---|---|
| Log lines, error texts, and what they are given (entity id, separators) | What is said, not what happens. |
| `getattr` or `get` without its default, or with another one; `rsplit` with another limit on ids without a slash | Every runtime data has the field, and no id has one. |
| `False` or `None` as a start value spelled otherwise, limits at their exact value | Equivalent, or a limit of our own. |
| `region_names.by_map` and `room_last_settings` in the diagnostics | Debug only. |
| The map kept for the record when a start is replanned during a mission (`callbacks.py`), and the older field names beside `pmap_id` and `p2map_id` | Open: read and found right, not pinned by a test. |

### The code changed since 4.9.0 (23 December 2026, for 4.9.1)

`stuck.py` and `battery_estimate.py` whole, the changed lines of 15 other
modules (see *Only the changed lines of a large module* above): 768
mutants. Five more modules changed only in imports, texts or one call
and were left out. 611 were killed by the first run, 39 more by the tests added
then, each for a fault a user would meet:

- the stuck event on Prime without the robot's error code (AA10), and on
  Classic fired again by a restart while the robot is stuck (AA11);
- a second merge of rooms that forgets the name of the first lost one;
- the regions of a map asked for with another map's id or version;
- the names written to disk at every map read, or not after a rename;
- every room after the first lost one missing from the overdue list;
- a past Prime mission naming a merged room by its number, in the mission
  list and in the path;
- a map changed between the start and the first refresh not announced;
- the kept charging rates not read back after a restart, a level that
  stood still counted as a rate of 0, a phase that arrives with a resent
  level, and reports seconds apart.

118 survive:

| Survivors | Why no test |
|---|---|
| Log lines, `record_success`/`record_failure` texts, `exc_info` (54) | What is logged, not what happens. |
| `getattr` without its default, or with another one | Every runtime data has the field. |
| Limits in `battery_estimate.py` at their exact value, start values, `idle` spelled otherwise | As in the round of 17 December. |
| `region_names.former` in the Prime diagnostics | Debug only. |
| The care guides' context in the settings, the state read for the rest980 import | Not changed in substance: the lines only read the runtime data in another way. |
| `prime_former_room_names` already filled when the stored names are read | Never: they are read once, at setup. |
| Two traversal missions for a bootstrap in the setup's log line | A limit of our own. |

### mission_estimate.py, battery_estimate.py, estimate_quality.py (17 December 2026, 4.9.0rc3)

378 mutants, run with the tests of the three modules and of their callers
(`test_robot_profile_store`, `test_battery_wait`, `test_mission_queries`).
42 survived the first run; new tests and rows then killed 18 of them: a stretch of
cleaning or charging ended by its neighbour instead of its own end, the
robot's use per minute not passed on, a report of 0 or 100 % ignored, a
charge carried past 100 %, a charging rate taken from two reports seconds
apart, and a run with no duration or all of it recharging counted as a
whole-home run. 24 survive:

| Survivors | Why no test |
|---|---|
| `_mode` returning another word than `idle`; the start values in `BatteryClock.__init__` | Equivalent: any word but `drain` and `charge` is idle, and every start value is read only behind a check that it is set. |
| A report of 101 % accepted; the carry limit of 30 or 30.5 minutes; the charging interval at exactly 60 s; a recharge or a duration at exactly one minute; the window at 10 or 11 missions | Limits of our own (no defaults, no constants of our own). |
| A charging rate learned from two equal reports | Equivalent in effect: a rate of 0 credits nothing, as no rate does, and a full battery is held at 100. |
| `level is None and at is None`; `drain_per_min >= 0` | Equivalent: both are set together, and a rate of 0 is already falsy. |
| `getattr(data, "robot_profile_store")` without a default | Every runtime data has the field. |
| `mission_estimate_error`: an estimate or duration above 1 instead of 0, the rounding of the median | In the code before this round; a mission of under a minute has neither. |

### room_cleaning.py (13 December 2026, first pass)

3,423 mutants, run with the 25 test files that name the module.
2,323 killed in the first run (68 %); 1,100 survivors. A recheck of
each against the full suite takes about half a minute per mutant, ten
hours for this module, and was not done. The survivors were sorted
instead, by machine and then by reading:

| Group | Survivors | Outcome |
|---|---|---|
| Log calls and their arguments | 217 | Equivalent: what is logged, not what happens. |
| Texts of messages (the English fallback of a translated error) | 176 | Equivalent: the translation is shown; its key is checked by `tests/test_translations.py`. |
| Arguments of raises: `translation_domain`, `translation_key`, `translation_placeholders` | 85 | Caught by `tests/test_translations.py`, which mutmut cannot run (it reads the source). It only asked that the arguments be there; it now also checks that the domain is `DOMAIN` and that `translation_placeholders=None` gives a text needing placeholders none. Curated mutations X326, X327. |
| Other string literals: keys, attribute names | 134 | To read. |
| Everything else | 488 | To read. |

Read so far, with tests added (`tests/test_room_cleaning.py`, against
the fake robot and cloud):

- `clean_rooms` on Classic passes the robot's own `twoPass` and
  `noAutoPasses` into each region, and `False` when the robot reports
  neither (X328). The builder's tests hand it these values; nothing
  showed that `clean_rooms` reads them.
- The diagnostic record of a Classic room command (`sent_commands`)
  holds the map and the regions sent.

These kill 23 of the survivors read. Read and equivalent: `split("/", 1)`
against `rsplit` or a higher limit (a map id has no `/`), `bool(None)`
for `bool(False)`.

Second pass, the same day: `clean_rooms`, `_send_region_command`,
`_checked_pad_wetness` and `_raise_if_map_updating`. Real gaps, each
with a test now and a curated mutation:

- what `clean_rooms` hands on to the command, for every option, on
  both Prime paths (ids with their map, bare ids on a one-map robot)
  and on Classic through the action: `ordered`, the per-room
  `two_pass`, `smart_scrub`, `pad_wetness` and cleaning mode, and on
  Classic the mode the cleaning-mode select shows (X329-X333);
- on Classic, a zone numbered like a room each going with its own
  type, by name and by bare id, and a zones-only start without the map
  version (@FJSoninC's case, X334). No capture of the i3+ map has
  zones; the test adds two to its copy of the map;
- on Prime: no suction level at the top of a start where every room
  only mops (X335), the wetness key of a pick alone on a `padPlate`
  robot (X336), the lightest and heaviest wetness taken (X337), the
  robot id in the command (X338), the diagnostic record, the mission
  plan naming a zone by its bare id (X339);
- a robot updating its map refuses a room clean with its reason, on
  Prime (X340) and Classic.

Read and equivalent: the `notReady` default (any value other than 67
reads as ready); `region_wetness` without the modes (the command
builder leaves a vacuum-only room's wetness out again); the wetness
values passed on only when a key is known, and the key read again
when one is already there (the same value either way); the `zid_`
prefix in the second name loop of `available_rooms` (the first loop
already lists every zone it adds; that a room's alias or "hidden"
also reached the zone of its number was a fault of its own, since
fixed, X341-X343); the robot's name in a refused start, which only
the vendor's texts could carry.

Third pass, the same evening:

- **`_resolve_rooms`, 77 survivors: dead code.** Nothing in the
  integration called it; `prime_schedule_services.py` has its own
  function of that name. Its only callers were five tests, and
  `tests/test_services.py` held a reference copy of it with tests of
  that copy (and a test of command parameters it built itself). All of
  it is removed: code with tests of its own looks alive.
- **`clean_segments` (Classic, HA's Clean Area):** the order, the mode
  the select shows, the diagnostic record (X344, X345), and a room still
  sent when the account's copy of the map lists no rooms, where the
  stale-room check had nothing to compare against (X346).
- **Which map's rooms are offered.** `_maps_to_offer()` had tests of
  its own and a check that the four offering methods call it, but
  nothing showed that it reaches them: asked about no robot, it offers
  every map. Now tested through `available_rooms()` and `get_segments()`
  on both generations with two maps, rooms and zones (X347-X350), and a
  name given under Zone management to a room on the other map stays
  with that map (X351).

Read and equivalent: the defaults of `next(iter(by_map), ...)` once
`by_map` is known not to be empty; the warning when the robot stands on
another map (a log line inside `suppress`); a stale room's empty label;
`handed_out.get(rid, ...)`'s default (every id the alias loop reaches is
in it). Many `get_segments` survivors are an artefact of the run:
mutmut ran on Home Assistant 2025.5, which has no `vacuum.Segment`, so
the Classic list was empty whatever the code did. The new tests put a
stand-in in its place.

Left for the next pass: in `available_rooms`, which of a room and a
zone with one number and one name a name resolves to; the rest below
15 survivors a function.

### commands.py (13 December 2026)

340 mutants, run on Home Assistant 2026.10 with the tests of the
modules that build commands. 339 killed (99.7 %). The one survivor was
a parameter: `prime_region_start()` took the cleaning-mode select's pick,
but its only caller resolves the modes first and passed `None`. The
parameter is gone.

### mission_store.py (13 December 2026, first pass)

3,410 mutants, run on Home Assistant 2026.10 with the 34 test files
that use the module. 2,651 killed (78 %); 759 survivors: 102 in log
calls, 123 in strings, 534 others. Read so far:

- **`merge_latest_from_cloud()` was dead code**: nothing called it
  since every cloud refresh runs `backfill_from_cloud()`. Removed, with
  its tests. A test of the demand-cleaning evaluation after a cloud
  refresh replayed its own copy of the handler; it is replaced by one
  that runs the real handler against the fake cloud (X362).
- **`backfill_from_cloud()`**, at its edges: the end corrected with the
  start, the two-minute tolerance and the five-minute start rule at
  their limits, the nearest of several cloud missions, a settled mission
  corrected only when it has no length or starts where it ends, naive
  times read as UTC, each enriched record counted (X352-X355).
- **`_merge_cloud_fields()`**: whether it wrote, which decides whether
  the result is saved, for each correction; a correction from the cloud
  applied once (the existing test passed either way, as an error is
  never rewritten); the robot's own error code kept; an array the
  mission has kept; a timeline that is no object (X356-X358).
- **`adopt_missing_from_cloud()`**: the tolerance, the ten minutes a
  mission settles, the floor, a mission of no length, minutes, naive
  times, the room index rebuilt (X359-X361).

`tests/test_const.py::TestEveryReaderIsDeliberatelyPlaced` reads the
source and is left out of runs (`pyproject.toml`).

Second pass, the same evening:

- **`room_coverage_health()`** on a fixed clock with exact visits: the
  threshold with and without spread (including a spread under a day),
  the day it is reached, rounding, three intervals, the first day of the
  window, two visits at one time, naive times, a clock it cannot read
  (X363-X366). The earlier tests used distances far from every
  threshold.
- **`anomaly_reason()`**: each rule just at and just past its threshold,
  with a Hypothesis property that a mission within every threshold is
  never flagged and every reason is a known one (X367-X369).
- **`seed_room_runs()`**: every hand-over survived, because the tests
  of `room_times.learn_into()` use a stand-in for the store. Now tested
  on the real store, rooms named from each record's own map and the
  robot's default mode. The naming rule it shared with
  `learn_room_times()` as a copy is one method, `_learning_names()`
  (X370, X371).
- **`compute_rolling_stats()`** and **`compute_archive_stats()`**:
  areas of nothing, one area, no recharge or dirt, the thirty days, an
  unreadable value (it ended the scan in one mutant) (X372-X374).

Read and equivalent: the spread's length check in both statistics (they
need 20 values first); `effective_map` when both maps are empty; at
exactly two fifths of the usual area, a comparison of floats in square
metres.

Third pass: **`async_backfill_statistics()`**, 66 survivors, because
its tests captured the call to the recorder and checked the ids only.
A test against Home Assistant's own recorder (`recorder_mock`), which
checks the metadata and keeps what arrives, kills them and found a
fault: on Home Assistant before 2025.11 the recorder rejected every
import, as `unit_class` is unknown there, and logged an error instead
of writing anything. The metadata now carries only the fields the
running version declares. Mutation X375 is caught on the minimum
version only, so the curated probe runs there (X375-X379). Equivalent:
`has_mean` (both versions read `mean_type`), the rounding of the area
sum to three places.

Left: the functions below 15 survivors.

### mission_flow.py (13 December 2026)

197 mutants, run with the tests that use the module
(`test_mission_flow.py`, `test_recorded_missions.py`,
`test_callbacks.py`, `test_init.py`). 151 killed in the first run (77 %).

Of the 46 survivors, 11 were real gaps. Tests were added to
`tests/test_mission_flow.py`:

- the storage file as the last release wrote it (version 1) is read;
- a kept mission that is no object is dropped;
- a battery part that is no object is no mission number;
- a restart without a stuck robot leaves none behind;
- a change is written at once, not only every five minutes;
- a mission exactly a day old is still resumed.

They kill all 11 (162 of 197, 82 %). The 35 left are equivalent by
reading. They were rechecked against the module's tests, not yet
against the full suite:

| Where | Why no test can tell |
|---|---|
| Log texts and `exc_info` in `async_load` and `announce` (11) | What is logged, not what happens. |
| Name of the write task in `_write` (4) | A label for Home Assistant's task list. |
| Initial values in `__init__` (6) | `async_load` sets each before it is read. |
| `data = None` → `""` after an unreadable file | Both are empty: `("" or {}).get(...)`. |
| `_last_saved = None` → `""` in `restore` and `forget` | Either differs from any snapshot, so the next `keep` writes. |
| `store is not None and owner` → `or` in `_write` | `async_load` sets both together. |
| Key names of the change comparison in `keep` (4) | The comparison only needs to differ when the state does. |
| `current_mission_zones` written under another key (2) | `RESUME_FIELDS` already writes the zones under their own name. |
| Heartbeat `<` → `<=`, `saved_at or 0` → `or 1` (2) | A write one moment later; `saved_at` is always set. |
| Bounds in the stuck clock (`1e-6` → `1.000001`, `max(0.0` → `max(1.0`) (2) | Only the value of a time already long past changes; it stays above 0. |

