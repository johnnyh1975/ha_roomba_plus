[Roomba+](../README.md) › [Documentation](README.md) › Architecture

# Architecture

Written after a review in July 2026, at ~45,000 lines of integration code and 4,282 tests. It
exists because none of what follows was written down anywhere — it lived in docstrings scattered
across 44 files, which meant every contributor had to rediscover it.

Kept deliberately short. Where a decision has a long history, the code says so at the point where
it matters; this file is the map, not the territory.

---

## Two connection types, one integration

The single most important thing to understand: a robot is either **Classic** or **Prime**, and
almost nothing about how they get their data is shared.

| | Classic | Prime (V4) |
|---|---|---|
| Transport | local MQTT/TLS on your LAN | iRobot's cloud (AWS IoT over WebSocket) |
| Library | `roombapy` | `roombapy-prime` |
| Setup path | `_phase_*()` in `__init__.py` | `_prime_phase_*()` in `__init__.py`, run by `_async_setup_entry_prime()` |
| Which one | `RoombaData.connection_type` — the single source of truth |

`connection_type` is the only correct way to ask. There is no boolean flag, no `if prime_robot is
not None`, no SKU check at runtime.

**SKU-based detection exists but belongs to setup only** — `is_prime_sku()` lives in
`roombapy-prime` (it is protocol knowledge, and the diagnostic tools need it too). It decides which
setup path a *new* config entry takes. After that, `connection_type` is authoritative.

---

## Where data comes from

Four coordinators, each with a genuinely different shape. They are separate on purpose: mixing
differently-shaped sources into one would force every listener to ask what kind of update just
arrived.

**`IrobotCloudCoordinator`** (Classic) — polls iRobot's cloud REST API for mission history, maps
and geometry. The only polling coordinator.

**`PrimeCoordinator`** — push, no polling. Consumes `watch_mission_timeline()`, one event per real
mission event.

**`PrimeStatusCoordinator`** — push, no polling, but seeded once at startup. Carries all eight
named shadows plus the classic/unnamed one. Seeded because the push side only delivers *changes*,
so a slow-moving value like battery percentage would otherwise show nothing for hours.

**`PrimePartsCoordinator`** — the one genuinely polling coordinator, every six hours. Consumable
parts come from a REST endpoint that nothing pushes, so it has to ask. It asks rarely: consumables
move on a scale of cleaning hours, and hammering someone else's cloud API for a number that shifts
a few times a day would be rude.

Classic's own live state does not go through a coordinator at all — it arrives via callbacks
registered on the `roombapy` client (`callbacks.py`).

**One cloud login per account, as of v4.3.** Every cloud request of both generations goes through
roombapy-prime; the integration no longer has a cloud client of its own (`cloud_api.py` is gone).
`cloud_account.py` keeps one `CloudAccount` per set of credentials for as long as an entry uses
it: the first entry to start logs in, the others take that login, and the last one to unload
drops it. `IrobotCloudCoordinator` gets its `ClassicRestClient` from the account, and a 403 seen by
several robots at once costs one relogin. A Prime entry takes its *first* login from the account;
`PrimeRobot` keeps its own relogin for the MQTT token until roombapy-prime 0.5. Why a cloud call
failed reaches the user through the error's `reason`, one translated text per reason
(`cloud_errors.py`).

**Both halves are async as of v4.2.** The Classic side ran on roombapy 1.x, a synchronous library
driven from a paho-mqtt thread, so every command went through `hass.async_add_executor_job()` — 46
call sites of it. roombapy 2.x is async throughout (aiomqtt), so those are plain `await` now, and
`RoombaFactory` gave way to constructing a `RoombaClient` directly.

**Two connect fixes roombapy 2.0.2 lacks** (`mqtt_session.py`). Before every local connect the
integration gives roombapy an aiomqtt whose `Client` carries them:

- **A connect attempt that does not complete is closed.** aiomqtt leaves the socket open when its
  enter fails or its caller gives up, and a Classic robot takes one local connection at a time, so
  each such attempt locked out the next until Home Assistant restarted (#230, #265). Proposed to
  roombapy as pschmitt/roombapy#631.
- **A subscription the robot never acknowledges does not end the session.** Firmware 3.5.x (Roomba
  671, 675, 694) and apparently the Combo Essential never send a SUBACK; they publish their state
  regardless. roombapy 2.x waited for it, timed out after 10 s and dropped the session on every
  reconnect, so these robots never connected (#265, pschmitt/roombapy#624). It now waits 3 s and
  carries on.

Each fix steps aside once the installed roombapy carries it; the module goes when no supported Home
Assistant pins an older one.

What did **not** move into the event loop: map rendering, UMF alignment and the backup ZIPs. Those
are CPU- and I/O-bound, and 20 executor calls remain for them deliberately.

### One thing worth knowing about push streams

A push stream that stops **delivering** without ever **raising** is invisible to error handling —
the generator simply never yields again. Both Prime coordinators therefore write
`RoombaData.last_mqtt_message_ts` on every message, which the staleness checks read. This was
missing for Prime until a field report where two independent sensors froze while the integration
reported itself healthy.

---

## Reconnects live in the library, not here

`roombapy-prime` owns all reconnection, with its own backoff and a lock that stops concurrent
watchers tearing down each other's shared connection. This integration calls `connect()` once and
consumes the resulting generators.

The outer retry loops in `prime_coordinator.py` are a safety net for the generator dying entirely,
not a second reconnect layer. If one fires, something unusual happened.

---

## Where state lives

`RoombaData` (`models.py`) is `config_entry.runtime_data` — one object per robot, reachable from
every entity.

It is **large** — 47 fields — mixing Classic-only health tracking, Prime-only runtime state and
shared infrastructure (coordinators, ten stores).

### Which stores each generation gets, and why

Ten persistent stores exist. Classic robots get all of them; Prime robots get four, and the split is
not arbitrary.

| Store | Prime | Reason |
|---|---|---|
| `mission_store` | yes | Filled from the cloud's mission history over REST |
| `maintenance_store` | yes | Records when the USER changed a part — never generation-specific |
| `mission_timer_store` | yes | Driven by phase transitions, which Prime reports |
| `robot_profile_store` | yes | Its `update_mission_stats` half works on plain mission records |
| `geometry_store` | no | Derived from pose data |
| `grid_store` | no | Derived from pose data |
| `room_seg_store` | no | Derived from pose data |
| `outline_store` | no | Derived from pose data |
| `trajectory_store` | no | Derived from pose data |
| `freeze_snapshot_store` | no | Exists solely to back up the pose-derived stores against a firmware change that stops pose delivery. For a robot that never delivered poses it has nothing to protect. |

## The pose pipeline (900-series)

A 900-series robot keeps no map of its own: it reports a position stream
and forgets everything at the end of each mission. Everything spatial
Roomba+ offers on these robots is derived from that stream, in one
chain, and each step depends on the one before it being sound.

```
MQTT pose
  └─ image.py::_handle_pose        axis swap, cm→mm
       ├─ MapRenderer.add_pose      marks discontinuities  →  live view
       └─ _mission_points           →  anchoring  →  grid  →  outline
                                                          →  room segmentation
```

**Discontinuities are marked, never dropped** *(v4.0.0a43)*. A pose that
could not plausibly follow the previous one is kept, and the index is
recorded as a break; only the drawn *line* is split there. Discarding it
used to leave the previous pose as the comparison anchor, so every later
real position measured against a stale point — a cascade confirmed in
the field.

**The plausibility threshold measures itself.** `_allowed_step_mm`
combines the median of recent message intervals with a high percentile of
observed step speeds. Both are robust statistics on purpose: an average
would be pulled upward by the very stalls and jumps the check exists to
catch. The constants that remain are fallbacks for the first few poses of
a mission, not the operating values.

**Segments are the unit of trust.** `trajectory_segments` splits a
mission at its breaks. Within a segment the frame is consistent, so
interpolating between poses and stamping along the path are meaningful;
across segments neither is, until the two frames have been related.

**Anchoring decides what reaches the grid.** The dock verifies the
position of the segment that ends there. Earlier segments are matched
against known coverage by `segment_anchoring`, which slides and turns
the pattern and returns `None` unless one placement clearly wins. A
refused segment is left out of the stored grid — it still draws in the
live view. This asymmetry is deliberate: a missing segment costs
coverage the next mission re-drives, a misplaced one corrupts an
accumulated map that nothing repairs.

All four Prime stores were left at `None` from v4.0.0a0 until v4.0.0a14 — around 30 sensor lookups
read from nothing while the data was available. **Creating a store was only half of each fix**: the
Prime branch of `sensor.async_setup_entry` returns before the mission sensors are built, so a filled
store still had no reader; and `mission_timer_store` needed phase transitions fed to it or it would
have persisted an empty file forever.

That shape — working data that no entity consumes — has appeared three times in this project.
`PrimeMapImage` was unreachable for a whole release because `IMAGE` was missing from
`PRIME_PLATFORMS`, and `CLEAN_AREA` was advertised without the method that supplies the room list.
It is hard to diagnose because every individual piece tests fine.

**Size alone turned out not to be the problem.** A review looked for the usual suspects and found
none: no mutable-default bugs, no paired fields drifting apart, and each writer coherent within its
own module. Most fields are read by five to seventeen modules, which is exactly what a
`runtime_data` container is for.

What it *did* find was four fields left behind when v3.5.0 removed the Repair Issues they fed. Two
were never written again; two were recomputed on every cloud update — including a median over ten
mission records, in two separate places — for a consumer that had not existed for two minor
versions. All four are gone, and a guard test now names any field nothing outside `models.py`
references.

**The rule that makes a container this size decidable** is in the class docstring: ephemeral state
belongs here, anything that must survive a restart belongs in a Store. That rule was previously
written on two of the dead fields and would have been deleted with them.

Persistent state lives in stores under `hass.storage`, keyed by entry id — `MissionStore`,
`MissionArchive`, `GeometryStore`, `GridStore`, `RobotProfileStore`, `OutlineStore` and others.

**`STORAGE_VERSION` is deliberately two separate numbers**: `_HA_STORE_VERSION` (pinned, passed to
`Store()`) and `PAYLOAD_VERSION` (our own marker). Conflating them raises `NotImplementedError` on
upgrade for every existing install.

---

## Migrations

`migrations.py`, ~2,100 lines, one block per schema version with the full history in its docstring.

Migrations only ever grow: every historical version has to stay forever, because somebody is still
on it. Nothing here is ever deleted.

`__init__.py` re-exports `async_migrate_entry` because Home Assistant looks for it on the
integration module. Dropping that re-export would not fail loudly — HA would conclude there are no
migrations and silently stop upgrading every existing install. A test guards it.

---

## Guards

These checks run in CI and no test can replace them, because each covers a
class of mistake that leaves every test passing.

| Check | What it catches |
|---|---|
| `check_generation_parity.py` | A call added to the Classic branch and not the Prime one. Found on its first run: services were never removed when the last entry was a Prime robot. |
| `check_request_budget.py` | A polling entity making cloud calls, or the same call twice in one method. Found on its first run: the Prime calendar polling every 30 seconds with two calls, roughly 5,760 requests a day. |
| `check_late_imports.py` | A late import with no stated reason. Established that **none** of this package's 45 late imports guards a real circular import. |
| `list_assumed_tests.py` | Tests asserting on wire formats nobody has confirmed. `assetId` sat green for months on a key that turned out to be `robot_id`. |
| `check_no_executor_coroutines.py` | A roombapy coroutine handed to `async_add_executor_job()`. It runs in a worker thread, returns a coroutine object nobody awaits, and the robot never sees the command. Neither mypy nor the tests can see this: the executor's signature accepts any callable, and a mocked robot accepts the call either way. The 4.2 migration passed 6,197 tests against a build with 46 of them. |
| `filterwarnings` in `pyproject.toml` | A RuntimeWarning anywhere in the suite. Not a script — pytest itself fails the run. The suite carried 41 warnings for a long time, 31 of them "coroutine … was never awaited"; none was a real bug, but a warning that is always there is one nobody reads, and a genuine missing `await` looks exactly the same. `tests/conftest.py` provides `hass_mock()` and `entry_mock()` for the four routes production uses to launch background work, plus an autouse fixture for the fifth. |
| `check_ci_pins_match_manifest.py` | A workflow installing a different library version than `manifest.json` pins. The manifest is the only pin a user gets; a workflow that differs tests a build nobody runs, and passes while doing it. Through the 4.2 migration the manifest said roombapy 2.0.1 while one job still installed 1.9.1. |
| `check_client_attributes.py` | An attribute read off the robot client that roombapy does not have. The client is typed `Any` on the entity base, so mypy checks nothing there — across all 25 entity modules. Two renamed attributes survived the 4.2 migration that way, one of which would have made the connectivity sensor raise on every state read. |
| `check_issue_ids.py` | A repair issue about one robot whose id does not carry its entry id. With two robots one robot's check cleared or replaced the other's notice (4.6.12); a copy with one id shared again passed the whole suite. |
| `check_delay_saves.py` | A class that saves via `async_delay_save` with no flush on unload or removal. Forgotten four times before the check existed. |
| `check_capability_reads.py` | A robot predicate (`is_braava`, `is_mop`, `has_clean_base` ...) called outside `capabilities.py`, or a new generation branch other than `connection_type` (`prime_robot is None`, an SKU's letters). One decision made at several places was the largest class of field fixes since 4.5.1; the remaining branches keep their count, which may only go down. |
| `check_silent_excepts.py` | A new `except Exception` that only passes, continues or returns. It hides the failure from every log and every mission replay; the modules that still have some keep their count, which may only go down. |

Each has an allowlist requiring a written reason, and a test asserting
that the reasons are not placeholders -- ten entries reading "as above"
failed that test on the first attempt.

**Before each minor version:** `python scripts/mutation_probe.py` puts
fixed defects back into a copy of the repository, one at a time, and
reports any that no test notices (the review of 28.11. found two). It is
not in CI because a survivor needs a person to write the missing test;
CI only checks that every mutation still applies.

## Known weaknesses

Recorded because a review that stays in one person's head is not a review.

- **Delayed saves need an explicit flush on unload.** Several objects persist via
  `Store.async_delay_save`, which coalesces a burst of writes into one. Without a matching
  `async_save` on unload or removal, a RELOAD can have the old instance's pending write land after
  the new instance has already loaded — overwriting fresh state with stale, which is worse than
  losing the update. The flush was forgotten four times, so `scripts/check_delay_saves.py` now fails
  for any class that saves delayed without a method that writes now and runs on unload or removal.

- **The Prime and Classic branches diverge silently.** `async_setup_entry`, `async_unload_entry` and
  most platform setups have a `CLOUD_ONLY` branch that returns early. Anything added to the Classic
  path afterwards is not inherited, and nothing flags it. Three separate gaps were found this way in
  one session: the timer flush above, the long-term statistics backfill, and the hour meter a
  maintenance reset is recorded against — which recorded 0 for Prime, making every interval since a
  reset read as the robot's entire lifetime.

  The useful question when touching either path: *what does the other branch do here that this one
  does not?*

- **Entities cost cloud requests, and nothing measures that.** Two bugs in one session came from the
  same question — *what does this cost per day?* — rather than from anything failing.

  `SwitchEntity` polls every 30 seconds by default. The schedule switches read from the cloud in
  `async_update`, so three schedules meant roughly 8,600 requests a day for data that changes when
  somebody edits a schedule in the iRobot app. And the Prime room map called `get_map_metadata()`
  twice per refresh — for identical data, while the comment beside the second call claimed it reused
  the first.

  Neither shows up in a test. Both were found by counting requests per entity per day, which is
  worth doing whenever a new entity or a new refresh path is added.

- **`_handle_mission_end()` in `image.py`.** Eight releases have patched that one method, and
  **four of those were ordering fixes** — each shipped as a real bug first.

  Splitting it into named steps was considered and rejected: the dependencies do not flow through
  values but through seven shared stores as side effects. A signature cannot express "this must run
  after GridStore already contains the current mission", so extraction would move the constraint
  further from the code that depends on it. The ordering constraints are now stated together at the
  top of the method, and two of them are enforced by a test — verified by reintroducing the real
  v3.2.1 bug and watching it fail.

  The image platform is three files since 4.7.0: `image.py` holds the Classic maps and the platform
  setup, `image_prime.py` the Prime cleaning map, rooms map and floor plans, and `image_common.py`
  the drawing both generations share (room fills, walls and doors, the floor plan picture). The
  Classic maps share their mission and dock helpers, which is why they stay together.
- **Rules and runners outside the entity modules.** `mission_rules.py` holds the rules about room
  events, mission scope and Prime start refusals that used to sit in `const.py`; `const.py` keeps the
  values they read. `favorites.py` runs a saved favourite for the buttons and the `run_favorite`
  action, and `commands.py` builds every mission start payload. `services.py` imports no platform
  module.
- **`vacuum.py` checks `connection_type` at six separate points** inside one class. Four identical
  copies of the same transport branch were collapsed into `_async_send_verb()`; the remaining ones
  differ in behaviour rather than merely in transport.

  A first version of this note proposed an `IRobotVacuumPrime` subclass. **That was wrong**, and
  the reason is recorded here so nobody tries it: the entity class is chosen by *device capability*
  (BraavaJet / RoombaVacuumCarpetBoost / RoombaVacuum), and connection type is orthogonal to it. A
  Prime robot can be any of the three, so subclassing would need `BraavaJetPrime`,
  `RoombaVacuumCarpetBoostPrime` and so on — a combinatorial explosion to remove one if-statement.
- **`sensor_core.py` sits at ~42% coverage**, up from 32%. Consumable arithmetic, the countdown
  tick and availability logic are now covered; the remainder is `extra_state_attributes` and the
  schedule-parsing helpers.
- **`config_flow.py` at ~51%**, up from 45%. The setup error paths a user hits before they have any
  entity or log to inspect are now covered — wrong credentials, rate limiting, certificate
  problems, and the pairing step's two fallbacks to manual entry. The remainder is discovery and
  reconfiguration.

---

## Testing

5,593 tests, ~85 seconds. More test code than production code.

### Test files follow source modules

Reorganised August 2026. Sensor tests had accumulated in one
`test_sensor.py` regardless of which module they exercised — it reached
5,351 lines while `test_sensor_rooms.py` had 51 for a 1,481-line module.

Finding them took three passes, each catching what the last missed:

| pass | looks for | example it found |
|---|---|---|
| imports | `from ...sensor_cloud import` | six `CloudSmartZoneSelect` classes |
| class names | `CloudHistorySensor` | the `Mh*` classes, which reached it via the facade |
| function names | `_mop_tank_status` | eleven classes, 72 tests, in `sensor_helpers` |

The third pass was the largest, and it existed only because
`sensor_helpers.py` is almost entirely functions — a class-name search
cannot see it.

What remains in `test_sensor.py` is what belongs there: tests of the
sensor list as a whole — that every description uses its helpers, that
no `value_fn` raises on absent data, that translation keys stay
consistent.

**One thing the move surfaced.** Two files each defined a `_select`
helper for different entities. Merging them would have let the second
definition win silently, leaving one group of tests exercising the wrong
entity and still passing.

### mypy: run it against an installed roombapy-prime

`mypy.ini` runs `--strict` with no disabled error codes. It passes — but
only against the library as it is **built and installed**, which is what
CI does:

```bash
pip install --no-deps --force-reinstall ./roombapy-prime
```

An editable install (`pip install -e`) lets mypy read the working tree
instead of the package, and the two disagree. a38's CI failed with nine
errors that were invisible locally for exactly that reason: the working
tree re-exports `TimeEstimates` on a plain import line, and resolved
`payload` more loosely than the built package's `dict | str`.

Editable is right for iterating on the library. It is wrong for
believing a clean mypy run.

Two more things CI checks that a local run does not:

- **Hassfest** validates `manifest.json`, including that keys are
  `domain`, `name`, then alphabetical. A guard test covers the ordering
  now, because inserting `quality_scale` where it read naturally broke
  it.
- **The Typing job installs mypy; the Test Suite job does not.** A test
  that shells out to a tool has to ask whether its own job has that
  tool — `pytest.importorskip` rather than a failure that reads like a
  real one.

### Conventions

Two worth knowing:

- **Every new `EntityDescription` with a `translation_key` needs entries in all seven language
  files** before merge. Entity ids derive from the *translated* name on first registration, so a
  missing translation permanently mis-slugs entities for users in that locale. Guard tests enforce
  this.
- **Watch for over-broad `suppress`/`except`.** Three separate bugs in one session were hidden by
  error handling wide enough to swallow the evidence — including a test that suppressed the very
  exception proving it called a function that did not exist.

---

[Documentation home](README.md) · [Troubleshooting](TROUBLESHOOTING.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
