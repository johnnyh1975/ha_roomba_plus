[Roomba+](../README.md) › [Documentation](README.md) › Architecture

# Architecture

The map of the integration for anyone changing it. First written after a review in July 2026,
rewritten for 4.7.0 against the code: every rule below was checked where it is enforced, and the
known weaknesses against the review of November 2026.

Kept deliberately short. Where a decision has a long history, the code says so at the point where
it matters; this file is the map, not the territory. It names few numbers, because numbers in prose
go stale without anyone noticing. Where one matters, the section says how to measure it.

---

## Two connection types, one integration

The single most important thing to understand: a robot is either **Classic** or **Prime**, and
almost nothing about how they get their data is shared.

| | Classic | Prime (V4) |
|---|---|---|
| Transport | local MQTT/TLS on your LAN | iRobot's cloud (AWS IoT over WebSocket) |
| Library | `roombapy` | `roombapy-prime` |
| Setup path | `_phase_*()` in `__init__.py` | `_prime_phase_*()` in `__init__.py`, sharing a `_PrimeSetupContext` |
| Which one | `RoombaData.connection_type` — the single source of truth |

`connection_type` is the only correct way to ask. There is no boolean flag, no `if prime_robot is
not None`, no SKU check at runtime. `check_capability_reads.py` counts the generation branches that
remain and lets the count only go down.

**SKU-based detection belongs to setup only.** `capabilities.generation_for_sku()` decides which
setup path a *new* config entry takes, and picks Prime when in doubt. After that, `connection_type`
is authoritative.

**Both setups run in named phases.** The Classic setup always did; the Prime setup was one function
of over 500 lines until 4.7, which is why the two paths drifted apart unnoticed (see Known
weaknesses). Now each Prime phase can be read next to its Classic counterpart, and
`check_generation_parity.py` compares them.

---

## What a robot can do: asked, not decided again

`capabilities.py` answers every question about what a robot is and can do: generation, transport,
map tier, whether it reports a position, vacuum or mop or both, dock type, carpet boost, cloud
access, part counters, the battery profile. `compute()` returns a `RobotCapabilities` once at setup
and again when one of its signals changes; every reader asks `capabilities.of()`.

Before 4.7 the same decision was made at several places, and the places disagreed. That was the
largest single class of field fixes after 4.5.1. `check_capability_reads.py` fails when a robot
predicate is called outside `capabilities.py` and `const.py`.

Decisions that change how stored data must be read are kept in `CapabilityStore` and migrate by
name: the first, in 4.7.0b3, moved robots from the 900-series battery profile to their own and
relearned what depended on it, once.

## How a mission is started: one builder

`commands.py` builds every start and room command, whichever button, action or select sends it.
`tests/command_matrix.py` records what each path sends, and `check_command_path_parity.py` reports
what one path does that another does not. Before 4.7 the same payload was assembled in several
places, and a fix to one missed the others.

---

## Where data comes from

Five coordinators, each with a genuinely different shape. They are separate on purpose: mixing
differently-shaped sources into one would force every listener to ask what kind of update just
arrived.

| Coordinator | Generation | How |
|---|---|---|
| `IrobotCloudCoordinator` | Classic | polls iRobot's cloud REST API for mission history, maps and geometry |
| `PrimeCoordinator` | Prime | push: `watch_mission_timeline()`, one event per mission event |
| `PrimeStatusCoordinator` | Prime | push, seeded once at startup: the eight named shadows and the unnamed one |
| `PrimePartsCoordinator` | Prime | polls the parts endpoint every six hours |
| `PrimeScheduleCoordinator` | Prime | polls schedules and quiet hours every fifteen minutes, for the calendar and the switches together |

`PrimeStatusCoordinator` is seeded because the push side only delivers *changes*, so a slow-moving
value like battery percentage would otherwise show nothing for hours. The two Prime pollers ask
rarely on purpose: parts move on a scale of cleaning hours, schedules when someone edits one in the
app.

Classic's own live state does not go through a coordinator at all: it arrives via callbacks
registered on the `roombapy` client (`callbacks.py`).

**One cloud login per account.** Every cloud request of both generations goes through roombapy-prime;
the integration has no cloud client of its own. `cloud_account.py` keeps one `CloudAccount` per set
of credentials for as long as an entry uses it: the first entry to start logs in, the others take
that login, and the last one to unload drops it. A 403 seen by several robots at once costs one
relogin. Why a cloud call failed reaches the user through the error's `reason`, one translated text
per reason (`cloud_errors.py`).

**roombapy-prime is pinned to an exact version** in `manifest.json`, and `check_ci_pins_match_manifest.py`
makes every workflow install that one.

**Both halves are async.** roombapy 2.x is async throughout (aiomqtt), so commands are plain
`await`. What did **not** move into the event loop: map rendering, UMF alignment and the backup
ZIPs. Those are CPU- and I/O-bound and run in the executor deliberately.

**Two connect fixes roombapy 2.0.2 lacks** (`mqtt_session.py`); 2.0.3 has both. Before every
local connect the integration gives an older roombapy an aiomqtt whose `Client` carries them:

- **A connect attempt that does not complete is closed.** aiomqtt leaves the socket open when its
  enter fails or its caller gives up, and a Classic robot takes one local connection at a time, so
  each such attempt locked out the next until Home Assistant restarted (#230, #265;
  pschmitt/roombapy#631).
- **A subscription the robot never acknowledges does not end the session.** Firmware 3.5.x (Roomba
  671, 675, 694) and apparently the Combo Essential never send a SUBACK; they publish their state
  regardless. roombapy 2.x waited for it and dropped the session on every reconnect (#265,
  pschmitt/roombapy#624). It now waits 3 s and carries on.

Each fix steps aside once the installed roombapy carries it; the module goes when no supported Home
Assistant pins an older one.

### One thing worth knowing about push streams

A push stream that stops **delivering** without ever **raising** is invisible to error handling —
the generator simply never yields again. Both push coordinators therefore write
`RoombaData.last_mqtt_message_ts` on every message, which the staleness checks read.

---

## Reconnects live in the library, not here

`roombapy-prime` owns all cloud reconnection, with its own backoff and a lock that stops concurrent
watchers tearing down each other's shared connection. This integration calls `connect()` once and
consumes the resulting generators.

The outer retry loops in `prime_coordinator.py` are a safety net for the generator dying entirely,
not a second reconnect layer. If one fires, something unusual happened.

---

## Where state lives

`RoombaData` (`models.py`) is `config_entry.runtime_data`: one object per robot, reachable from
every entity. It is large and mixes Classic-only tracking, Prime-only runtime state and shared
infrastructure. Size alone turned out not to be the problem: most fields are read by many modules,
which is what a `runtime_data` container is for. Two checks keep it honest:
`check_runtime_data_reads.py` fails on a read with `getattr`, so mypy sees every field name, and
`check_never_filled.py` on a field created empty and never filled.

**The rule that makes a container this size decidable** is in the class docstring: ephemeral state
belongs here, anything that must survive a restart belongs in a store.

**Stores.** Each robot keeps its persistent state in files under `hass.storage`, keyed by entry id.
`_STORAGE_KEYS_TO_REMOVE` in `__init__.py` lists them all; removing an entry removes every one, and
a test collects every per-entry key from the code and checks it against that list (the capability
store escaped it from 4.7.0b3 to b7). The backup action takes each store or says in a written reason
why not (`services.py`).

The pose-derived stores exist for Classic robots only, and the split is not arbitrary:

| Store | Prime | Reason |
|---|---|---|
| `mission_store` | yes | Filled from the cloud's mission history over REST |
| `maintenance_store` | yes | Records when the USER changed a part — never generation-specific |
| `mission_timer_store` | yes | Driven by phase transitions, which Prime reports |
| `robot_profile_store` | yes | Learned durations and room times work on plain mission records |
| event latches (`repairs.py`) | yes | Which once-per-occurrence events have fired, so a restart does not repeat them |
| `CapabilityStore` | yes | Capability decisions and their migrations |
| `geometry_store`, `grid_store`, `room_seg_store`, `outline_store`, `trajectory_store` | no | Derived from pose data |
| `freeze_snapshot_store` | no | Backs up the pose-derived stores against a firmware change that stops pose delivery; a robot that never delivered poses has nothing to protect |

Prime keeps its own files for the floor plan, the live map bundle, room names and the mission
archive.

**A store created is half a feature.** All four Prime stores were left at `None` from v4.0.0a0 until
v4.0.0a14, around 30 sensor lookups reading from nothing while the data was available. The same shape
has come back since: working data that no entity consumes, or an entity that never sees its data.
The 4.7.0b5 case: with the *Cleaning path* map disabled, Home Assistant never added the entity, and
the learning that ran in its `async_added_to_hass` never started; `async_learn_without_entity` now
runs it. It is hard to diagnose because every individual piece tests fine, which is why the replay
tests below set up the real integration.

**`STORAGE_VERSION` is deliberately two separate numbers**: `_HA_STORE_VERSION` (pinned, passed to
`Store()`) and `PAYLOAD_VERSION` (our own marker). Conflating them raises `NotImplementedError` on
upgrade for every existing install. A field added to an existing store is read with a default and
needs neither.

**Learned room times keep their runs.** `room_times.py` keeps, beside each room's running mean, the
run each mission contributed, so one mission can be taken out of the learning and put back exactly
(`exclude_mission_from_learning`, 4.7.0b6).

---

## One mission flow, and what builds on it

**Applies to the code, Classic only unless said.** A mission's start and end are decided once, in
`callbacks.py`, and announced by `mission_flow.py`; the mission record, the map and the cloud refresh
after a mission listen:

```mermaid
flowchart LR
    M["Robot's messages"] --> C["callbacks.py<br/>decides start and end"]
    C --> F["mission_flow.py<br/>announces them"]
    F --> R["Mission record"]
    F --> P["Map and learning"]
    F --> K["Cloud refresh"]
```

Before 4.9 each read the robot's phases with its own rule, and a rule
corrected in one was missed in the next. The open mission is kept across a restart.

| Module | What it answers |
|---|---|
| `mission_request.py` | What a Classic mission was asked to clean, on which map, and by which command |
| `room_plan.py` | The rooms a Classic mission is planned to clean, and how long they should take |
| `mission_end.py` | What a Classic mission is recorded as when it is over, and who hears of it |
| `cloud_catch_up.py` | Asking the cloud for its report of a mission that just ended |
| `cloud_refresh.py` | What a refresh of the cloud's data sets off |
| `mission_handoff.py` | Will the robot take the next mission? (*Ready for a new mission*: docked, map saved and loaded again) |
| `battery_estimate.py` | The battery between two reports of a robot that reports about every 12 minutes |
| `mission_battery.py` | What a mission used, added up by leg across a recharge |
| `battery_wait.py` | What `min_battery: auto` waits for, and the start that waits (both generations) |
| `mission_estimate.py` | The time outside the rooms, and how long the whole home takes (both generations) |

Schedules have one shape for both generations (`schedules.py`). The actions write them through
`classic_schedule_actions.py` or the Prime coordinator, and `schedule_ownership.py` decides which
robot of a Prime household a schedule belongs to.

---

## One shape of a mission

**Applies to the code, all robots.** A mission reaches Roomba+ from the end of a Classic mission, the
iRobot cloud's history, the Prime history, and the stored file or an import. Each makes a
`MissionRecord` (`mission_record.py`), and whoever reads a mission reads its attributes. None means
that nothing is known, never zero.

- **The attributes have one name, the stored file keeps its keys.** `nMssn` is `number`, `pauseM`
  (Classic) and `paused_min` (Prime) are both `paused_min`. The file, the REST answers and the export
  still hold the old keys, so an older version can read the file.
- **A stored value that does not fit is kept, not read.** A key from a later version or a text where a
  number belongs goes to `unread` and is written back as it came. An entry without an id is left out,
  with a warning in the log.
- **The names iRobot's cloud uses are read in one place** for Classic, `mission_from_history()`
  (`mission_archive.py`). The cloud coordinator offers the result as `cloud_missions`, what the cloud
  gave, and `missions`, what figures are worked out from: the same, or while the cloud gives none, the
  stored missions it completed earlier.
- **The archives hold the same record.** The Classic one (`mission_archive.py`) keeps each cloud
  mission under the keys its file always had (`from_archive`, `to_archive`), with the cloud's timeline as
  it came. A new reader takes what it needs from the timeline. The only extracts stored beside it are
  `rooms_completed` and `room_visits`; missions archived before 4.9.3 have nothing else.
- **What happened in a mission is read in one place**, `mission_timeline.py`. `MissionRecord.events` is
  the timeline as `TimelineEvent`s, oldest first; a Prime history and the live report of a Prime robot
  go through the same `read_timeline()`. roombapy-prime knows the names of the fields, this module what
  they mean. A `RegionReport` answers what a reader asks of a room: `finished` (learned and measured
  figures), `cleaned` (the room history), `closed` (is the mission over), `pass_done`, `skipped`.
  `visits()` says from when to when the robot was in a room, by one rule, `visit_end()`.
- **A figure over many missions is worked out in one place**, `mission_statistics.py`: rates, totals,
  speed, dirt, trends, the last error, missions per charge, what is usual. Classic hands it the missions
  of the cloud's history, Prime those of the mission store. `MissionRecord.finished` says whether the
  robot finished a mission; a mission that got stuck and went on did.

---

## The pose pipeline (900-series)

A 900-series robot keeps no map of its own: it reports a position stream and forgets everything at
the end of each mission. Everything spatial Roomba+ offers on these robots is derived from that
stream, in one chain, and each step depends on the one before it being sound.

```
MQTT pose
  └─ image.py::_handle_pose        axis swap, cm→mm
       ├─ MapRenderer.add_pose      marks discontinuities  →  live view
       └─ _mission_points           →  anchoring  →  grid  →  outline
                                                          →  room segmentation
```

Robots that report no pose of their own can draw a path from positions requested about once a
second (`live_position.py`). Those positions are in the cloud map's frame, but the map's own angle
was wrong on some robots, which is why their turn is a setting (`live_path_turn`).

### Three position sources, one problem, no shared pipeline

| Source | Robots | Frame, unit | Who corrects | When the frame is lost | Feeds |
|---|---|---|---|---|---|
| Pose in the shadow (`image.py::_handle_pose`) | 900-series | the dock's, cm | Roomba+, backwards from the next dock contact (dock anchor) | after a stuck event: buffered until the dock | live view, room by position, stored grid, outline, room segmentation |
| Requested position (`live_position.py`) | Smart Map Classic (i, j, s) | the cloud map's, m, turned | the robot itself (vSLAM) | after a tank refill a j9+ answered in its own frame near the origin until it found its map: those answers are dropped (#271) | live view, room by position, device tracker, turn learning; no stored data |
| Live map stream (`image_prime.py`) | Prime | the cloud map's, m | the robot itself | not observed | the trail on the rooms map |

All three face the same problem: a robot loses its frame for a while. What differs is who knows the
truth. A 900-series has only its dock frame, so Roomba+ has to correct the stretch since the last
dock contact itself, with the heading it has learned at the dock. A Smart Map robot finds its map
again and its later answers are right, so only the interval has to be bridged. The consumers differ
as well. A shared pipeline would wrap strategies that share almost no code, and what the paths do
share already is shared: the renderer's breaks and one step length, `const.MAX_PLAUSIBLE_STEP_MM`.

**Discontinuities are marked, never dropped.** A pose that could not plausibly follow the previous
one is kept, and the index is recorded as a break. Discarding it used to leave the previous pose as
the comparison anchor, so every later real position measured against a stale point — a cascade
confirmed in the field. Everything drawn respects the breaks: the path line, and since 4.7.0b7 the
cleaned area under it. The breaks are saved with the path; a path saved before has every jump above
the step ceiling (3 m) found again on restore.

**The plausibility threshold measures itself.** `_allowed_step_mm` combines the median of recent
message intervals with a high percentile of observed step speeds. Both are robust statistics on
purpose: an average would be pulled upward by the very stalls and jumps the check exists to catch.
The constants that remain are fallbacks for the first few poses of a mission.

**Segments are the unit of trust.** `trajectory_segments.py` splits a mission at its breaks. Within a
segment the frame is consistent, so interpolating between poses and stamping along the path are
meaningful; across segments neither is, until the two frames have been related.

**Anchoring decides what reaches the grid.** The dock verifies the position of the segment that ends
there. Earlier segments are matched against known coverage by `segment_anchoring.py`, which slides
and turns the pattern and returns `None` unless one placement clearly wins. A refused segment is left
out of the stored grid — it still draws in the live view. This asymmetry is deliberate: a missing
segment costs coverage the next mission re-drives, a misplaced one corrupts an accumulated map that
nothing repairs.

**Rooms without positions.** Robots without a position learn which room they are in from phases
and drives (`callbacks.py`). On some robots a drive inside a room looks like a drive into the next;
with the iRobot account, `travel_rooms.py` compares each mission's drives with the cloud's room
changes and stops a robot's drives from moving the room when they disagree twice in a row.

---

## Migrations

`migrations.py`, one block per schema version with the full history in its docstring.

Migrations only ever grow: every historical version has to stay forever, because somebody is still
on it. Nothing here is ever deleted.

`__init__.py` re-exports `async_migrate_entry` because Home Assistant looks for it on the
integration module. Dropping that re-export would not fail loudly — HA would conclude there are no
migrations and silently stop upgrading every existing install. A test guards it.

---

## Guards

These checks run in CI (`scripts/check_all.sh` runs them all locally), and no test can replace them,
because each covers a class of mistake that leaves every test passing.

| Check | What it catches |
|---|---|
| `check_generation_parity.py` | A call added to the Classic branch and not the Prime one. Found on its first run: services were never removed when the last entry was a Prime robot. |
| `check_capability_reads.py` | A robot predicate called outside `capabilities.py`, or a new generation branch other than `connection_type`. Existing branches keep their count, which may only go down. |
| `check_command_path_parity.py` | One room-cleaning command path doing what another does not. |
| `check_prime_sources.py` | Prime code reading a Classic-only source. |
| `check_request_budget.py` | A polling entity making cloud calls, or the same call twice in one method. Found on its first run: the Prime calendar polling every 30 seconds with two calls, roughly 5,760 requests a day. |
| `check_runtime_data_reads.py` | A read of `runtime_data`, of a store or coordinator in it, or of an object's own attribute with `getattr`, which turns a name that does not exist into an empty value. The fields are read directly; `loaded_data(entry)` answers whether the entry is set up. |
| `check_never_filled.py` | An attribute created empty and never filled: a feature that does nothing. |
| `check_client_attributes.py` | An attribute read off the robot client that roombapy does not have. The client is typed `Any` on the entity base, so mypy checks nothing there. |
| `check_no_executor_coroutines.py` | A roombapy coroutine handed to `async_add_executor_job()`: it runs in a worker thread, returns a coroutine nobody awaits, and the robot never sees the command. |
| `check_delay_saves.py` | A class that saves via `async_delay_save` with no flush on unload or removal. Forgotten four times before the check existed. |
| `check_issue_ids.py` | A repair issue about one robot whose id does not carry its entry id. |
| `check_silent_excepts.py` | A new `except Exception` that only passes, continues or returns. Modules that still have some keep their count, which may only go down. |
| `check_function_size.py` | A new function of 100 or more, or of 200 or more, code lines; comments and docstrings do not count. Modules that still have some keep their count, which may only go down. |
| `check_source_tests.py` | A new test that reads the integration's source instead of running it: it passes with the behaviour broken. Test files that still have some keep their count, which may only go down. |
| `check_package_rules.py` | What no single test can hold because the next module can break it: a store's private attribute used from outside, a plain function handed to Home Assistant's scheduler (it runs in a thread), a warning that does not name its cause, a copied function, two tests of one name, a name `runtime_data` does not have, a stored file that outlives its entry, a platform with a branch for Prime that Prime never sets up. Each rule says why in the script. |
| `check_late_imports.py` | A late import with no stated reason. |
| `check_vendor_value_tables.py` | An integration value table that disagrees with the vendor's enum. |
| `check_service_schemas.py` | A field `services.yaml` advertises that its schema does not accept. |
| `check_ci_pins_match_manifest.py`, `check_roombapy_prime_pin.py` | A workflow testing a different library version than users get. |
| `check_translations.py` | A text missing from one of the eight translations, or a key Home Assistant rejects. |
| `check_text_code_match.py` | An error or repair text with a placeholder the code does not pass, or a Configure menu path the dialog does not have, in any language. Found on its first run: the unnamed-zones notice named a menu entry that seven translations call something else. |
| `check_text_use.py` | An error raised without a text of ours, an entity without a name or an icon, a class whose fixed name hides its translation, a menu entry without a label, and a text or icon nothing uses any more. |
| `check_doc_names.py`, `check_markdown_links.py` | A name, menu path or link in the docs that the code does not have. |
| `check_private_data.py` | A real address, MAC, robot id or account in an added line. |
| `check_coverage_per_module.py` | A module below 95 % line coverage, counted exactly rather than rounded. |
| `list_assumed_tests.py` | Tests asserting on wire formats nobody has confirmed. |
| `filterwarnings` in `pyproject.toml` | A RuntimeWarning anywhere in the suite. A warning that is always there is one nobody reads, and a genuine missing `await` looks exactly like one. |

Each check with an allowlist requires a written reason per entry, and a test asserts that the
reasons are not placeholders.

**Before each minor version:** `python scripts/mutation_probe.py` puts fixed defects back into a copy
of the repository, one at a time, and reports any that no test notices. It is not in CI because a
survivor needs a person to write the missing test; CI only checks that every mutation still applies.
Each field fix of the 4.7 line added its own mutation.

---

## Known weaknesses

Recorded because a review that stays in one person's head is not a review.

- **`RoombaMapImage` in `image.py` is the largest class in the integration**, and
  `_handle_mission_end()` in it has been patched more often than any other method, most of the
  fixes about ordering. The dependencies do not flow through values but through shared stores as
  side effects, so splitting it into named steps would move each constraint further from the code
  that depends on it; the ordering constraints are stated together at the top of the method and the
  worst two are enforced by a test. 4.7 moved the Prime maps out (`image_prime.py`, drawing shared
  in `image_common.py`) and made the learning independent of the entity being enabled, without the
  separate pipeline object the plan had. Since 4.9 the map no longer decides when a mission ends
  (`mission_flow.py`, above); the class itself is still to be split.

- **Field behaviour the code can only assume.** Several decisions rest on what robots were seen to
  do, not on a specification: which drives are room changes (`travel_rooms.py`), how a Prime robot
  handles a suction level sent with a start (#279, `prime_start_choice.py`; each `rw-settings`
  report is still logged by `prime_coordinator.py`), the frame of
  requested positions. Each such place says so in its docstring and keeps enough in the diagnostics
  to be checked against a field report.

- **The Prime and Classic branches can still diverge.** `async_setup_entry`, `async_unload_entry` and
  most platform setups branch by generation early. Anything added to one path afterwards is not
  inherited, and `check_generation_parity.py` sees only the calls it knows to compare. The useful
  question when touching either path: *what does the other branch do here that this one does not?*

- **Entities cost cloud requests.** `check_request_budget.py` catches a polling entity that calls
  the cloud, but not a new refresh path that calls it too often. Counting requests per entity per
  day is worth doing whenever a new entity or refresh path is added.

- **Delayed saves need an explicit flush on unload.** A pending `async_delay_save` landing after a
  reload has loaded the file overwrites fresh state with stale. `check_delay_saves.py` enforces the
  flush; a store saved some other way must flush the same.

---

## Testing

`pytest tests/` runs the suite; `scripts/check_all.sh` runs it with every check, ruff, strict mypy
against its baseline and the per-module coverage gate, as CI does. CI repeats the tests on the
oldest supported Home Assistant and a current one.

**Replay tests set up the real integration.** `tests/replay.py` runs the real setup with a real,
unconnected roombapy client, feeds recorded robot messages through it on one shared clock, and can
set up platforms for real; `PrimeReplay` does the same for a fake Prime robot. Most bugs that reach
users live between modules that each test fine, and only a test through the real setup sees them.
Mission recordings from testers (`mission_recording_start`) become such tests.

**Fixtures from before a refactoring.** `tests/fixtures/command_payloads.json` (every command path,
written by the code before the command builder existed) and `capability_decisions.json` (written
before `capabilities.py`) are compared with what the code does now. A refactoring that changes
behaviour fails there, not in the field.

### Test files follow source modules

`tests/test_<module>.py` for `<module>.py`; shared helpers in their own modules (`image_helpers.py`,
`replay.py`). Tests build objects through their constructors: setting private attributes on an
object made without `__init__` hid a missing attribute that broke presence scheduling on every Prime
robot.

### mypy: run it against an installed roombapy-prime

`mypy.ini` runs `--strict` with no disabled error codes. It passes — but only against the library as
it is **built and installed**, which is what CI does:

```bash
pip install --no-deps --force-reinstall ./roombapy-prime
```

An editable install (`pip install -e`) lets mypy read the working tree instead of the package, and
the two can disagree. Editable is right for iterating on the library. It is wrong for believing a
clean mypy run.

Two more things CI checks that a local run does not:

- **Hassfest** validates `manifest.json`, including that keys are `domain`, `name`, then
  alphabetical. A guard test covers the ordering.
- **The Typing job installs mypy; the Test Suite job does not.** A test that shells out to a tool
  has to ask whether its own job has that tool — `pytest.importorskip` rather than a failure that
  reads like a real one.

### Conventions

- **Every text with a `translation_key` needs entries in `strings.json` and all eight translation
  files** before merge. Entity ids derive from the *translated* name on first registration, so a
  missing translation permanently mis-slugs entities for users in that locale.
- **Watch for over-broad `suppress`/`except`.** Three separate bugs in one session were hidden by
  error handling wide enough to swallow the evidence — including a test that suppressed the very
  exception proving it called a function that did not exist.

### Measuring

The numbers this file used to carry went stale within weeks. To measure them:

```bash
pytest tests/ -q | tail -1                       # tests
cat custom_components/roomba_plus/*.py | wc -l    # integration lines
python scripts/check_capability_reads.py          # generation branches left
grep -c "Mutation(" scripts/mutation_probe.py   # defects the suite must catch
```

---

[Documentation home](README.md) · [Troubleshooting](TROUBLESHOOTING.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
