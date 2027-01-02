# Working on Roomba+

For people and coding agents alike. Roomba+ is a Home Assistant custom
integration for iRobot robots: Classic models over the local connection
(roombapy 2.x) and Prime models over the iRobot cloud (roombapy-prime).

**Read the [UX standard in CONTRIBUTING.md](CONTRIBUTING.md#ux-standard)
before you change anything people see**: dialogs, options, repairs,
entity names, actions, messages, docs. It is as binding as the rules
here. The full text is there; change it only there.

## Layout

| What | Where |
|---|---|
| The integration | `custom_components/roomba_plus/` |
| Its texts (English source) | `custom_components/roomba_plus/strings.json` |
| Translations, 8 languages | `custom_components/roomba_plus/translations/` |
| Tests | `tests/test_<module>.py`, one file per module |
| Repository checks | `scripts/check_*.py` |
| Release notes, one file per version | `release-notes/` |
| Docs: guides, reference, explanations | `docs/guides/`, `docs/reference/`, `docs/explanations/` |
| Upgrade notes | `docs/UPGRADING.md` |
| How the code works and why, by topic | `docs/development/` |

## Before you open a pull request

```bash
bash scripts/check_all.sh
```

It runs every check the CI runs: the repository checks, ruff, strict
mypy against its baseline, the test suite and the 95 % line coverage
each module must keep. CI then repeats the tests on two Home Assistant
versions, the supported minimum (2025.5, Python 3.13) and a current one
(Python 3.14); code has to work on both.

## Rules

1. **Every fix comes with a test that fails without it.** Run the test
   with the fix reverted and say in the pull request that it failed.
   Keep tests to the core of the change.
   A test runs the code and looks at the result; one that searches the
   source for a line passes with the behaviour broken
   (`scripts/check_source_tests.py`).
2. **One test file per module**: tests for `presence_manager.py` go in
   `tests/test_presence_manager.py`.
3. **Build objects through their constructors in tests.** Setting
   private attributes by hand on an object made without `__init__` hid a
   missing attribute that broke presence scheduling on every Prime robot.
   A config entry comes from `make_entry()` (`tests/config_entries.py`) and
   its runtime data from `runtime_data()`, or `prime_data()` for a Prime
   robot (`tests/runtime_data.py`): the real `RoombaData`, which refuses a
   field that does not exist and gives a mock of a store or coordinator the
   real one's names.
   Any other object, an entity above all, comes from `built()`
   (`tests/entities.py`), which runs its constructor; Home Assistant from
   the fixture `hass` or `hass_mock()`, and a stand-in for a class of ours
   from `stand_in(TheClass)` (`tests/clients.py`): both have only the real
   names. `scripts/check_package_rules.py` refuses `__new__` in tests.
4. **A task started with `async_create_task` catches what it can
   expect**, such as an unreachable robot. Otherwise the error surfaces only
   as "Task exception was never retrieved".
   Expected errors are caught by name (`expected_errors.py`).
   `except Exception` is only for a border that a mistake of ours must not
   cross, and logs with `log_unexpected`
   ([Errors](docs/development/errors.md), `scripts/check_silent_excepts.py`). A field of a typed object is read as
   an attribute; `getattr` is for names that come from a table. A default
   hides a field that does not exist.
5. **No private data**, not in code, tests, fixtures or docs. Use
   placeholders: `192.0.2.x` for addresses, `aa:bb:cc:dd:ee:ff` for MACs,
   `0123456789ABCDEF` for robot ids, `user@example.com` for accounts. The
   CI checks every added line (`scripts/check_private_data.py`).
6. **Never log passwords or tokens.** Diagnostics contain no address,
   password, hash or coordinates.
7. **Texts go in `strings.json` and all eight translations.** Keys are
   `[a-z0-9-_]`, and do not start or end with `-` or `_`; Home Assistant
   rejects anything else (`scripts/check_translations.py`).
   The prefix in an entity name ("Maintenance – …", "Missions – …",
   "Wi-Fi – …") is there on purpose: Home Assistant lists entities by
   name, and it keeps related ones together. A new entity that belongs
   to a group takes the group's prefix, in every language.
8. **No text or images from the iRobot apps.** Explanations and drawings
   here are written for this project. iRobot's error texts come from
   roombapy-prime.
9. **Docs say how things are now.** A visible change updates the one
   guide for its task (`docs/guides/`) and, where an entity, action or
   option changes, `python scripts/build_reference.py`: the pages under
   `docs/reference/` named `entities`, `actions` and `options` are
   generated, never edited by hand, and a test fails when they are out of
   date. Every section starts with an **Applies to** line (the robots
   page and the generated reference say it per row). History goes in
   the release notes, what a user must do in `docs/UPGRADING.md`.
   `scripts/check_doc_names.py` checks every name and menu path in the
   docs against the code.
10. **Leave versions to the maintainer.** No version bump in
   `manifest.json`, no new release-notes file; describe the change in the
   pull request and it is written up at release.
11. **Test the wiring against the fakes, not against mocks.** Where a
   test checks that one part reaches another (an action reaching the
   robot, the cloud coordinator reaching iRobot's cloud, a mission end
   reaching its report), use `tests/fake_classic_robot.py` and
   `tests/fake_irobot_cloud.py` with `tests/replay.py`, so the real
   roombapy client, roombapy-prime and coordinator run. For Prime,
   `PrimeReplay` stands in for the robot, the REST client and the
   account, and accepts only names and arguments the real
   `PrimeRobot`, `PrimeRestClient` and `CloudAccount` take. A mock takes any
   name and any argument, which is how a wrong id or a renamed attribute
   passed before. Where a test needs no more than a client to hand over,
   it takes `classic_client()`, `prime_client()`, `rest_client()` or
   `cloud_client()` (`tests/clients.py`): they have only the real names
   and refuse a call the real method would refuse. The fakes answer only what a recording or capture
   shows, and say where it comes from; what none shows is not answered,
   and a test that needs it sends it itself.
   Whether the parts work together over real connections is tested with
   the simulated robots of roombapy-prime-tools
   (`tests/test_simulated_home.py`). They show what Roomba+ does, never
   what a robot does: where a recording differs, the recording is right,
   and "tested on" in a pull request names real robots only.
   What an entity shows for a mission is tested from the recording to
   the state machine (`tests/test_entity_values.py`). Its snapshots show
   every value a change moves: a restructuring moves none, and a fix
   names the ones it moves in the pull request.
12. **Properties for what takes many inputs.** A resolver, a parser or a
   rule over mission records gets a Hypothesis property beside its
   example tests, in the module's test file. Pushes run 200 examples,
   the scheduled CI run 20 000 (`HYPOTHESIS_PROFILE`, `tests/conftest.py`).
   A failing example becomes an example test before the fix. Every
   night the changed lines go through mutmut; its list is read before a
   release (`docs/MUTATION_TESTING.md`).
13. **What people see follows the UX standard**
   ([CONTRIBUTING.md](CONTRIBUTING.md#ux-standard)).
14. **A mission is a `MissionRecord`** (`mission_record.py`), whether it
   comes from the robot, the iRobot cloud, the Prime history or the stored
   file. Read its attributes; a new figure is a new field there, and mypy
   then names every place that misspells it. Only that module knows the
   stored keys. Tests make one with `record_of()`
   (`tests/mission_records.py`) or by its constructor, not as a dict.
   What the robot does **now** is a `MissionStatus` (`mission_status.py`),
   by the same rules, in tests from `status_of()`
   (`tests/mission_statuses.py`). A command, the last one or one in a
   schedule, is a `RobotCommand` (`robot_command.py`), a map of the
   account a `CloudMap` (`robot_map.py`). What it says about its parts and
   what it has counted are in `robot_parts.py` and `robot_counters.py`, how
   it is set in `robot_settings.py`.
15. **A comment gives today's reason, in three lines at most, a docstring
   in six.** One that only repeats the code goes. What is
   longer or holds in several places goes on the page of its topic in
   `docs/development/`, once checked against the code or a recording, and
   the comment points to it
   ([what goes where](docs/development/README.md#what-goes-where)). No
   versions, dates or names of testers: they are in the commit and the
   release notes. This holds for tests too.
   `scripts/check_long_comments.py` refuses longer ones.
16. **The same on every robot, unless the robot cannot.** A function comes for Classic - ephemeral,
   Classic - Smart and Prime in one pull request
   ([rule 9 of the UX standard](CONTRIBUTING.md#easy-to-use)). What one of them cannot do is named
   with its reason: in `DELIBERATE` in `scripts/check_generation_parity.py`, and in the docs
   beside the **Applies to** line. Where roombapy-prime lacks a call for one kind, it is added
   there and not worked around here.

## Pull requests

Say which robot you tested on (model, firmware, Classic or Prime) and
whether a coding assistant helped. Both are fine; the maintainer reviews
and tests either way.

## Branches and releases

- **`main` changes only through pull requests**, merged when the
  required checks are green. Nothing is pushed to `main` directly.
- **Work for the next version happens on `dev-<version>`** (for example
  `dev-4.9`), which takes direct pushes.
- **Pre-releases** (`a`, `b`, `rc`) are released from the `dev-*` branch.
- **A published release cannot be changed**, neither its files nor its tag
  (immutable releases). `release.yml` makes a draft, uploads both ZIPs and
  only then publishes; a mistake means the next version number.
- **A stable release is released from `main` only.** Merge the `dev-*`
  branch into `main` with a pull request first, then run the release
  workflow from `main`. `release.yml` refuses a stable tag whose commit
  is not on `main` ("Refuse a stable tag that isn't on main").
