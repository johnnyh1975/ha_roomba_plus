[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Tests

# Tests

How the tests stand in for a robot and for iRobot's cloud, and what each stand-in can prove. The rules a test follows are in
[AGENTS.md](../../AGENTS.md#rules).

**Applies to:** all robots, unless a rule says otherwise.

## Which stand-in to take

| The test asks … | Take |
|---|---|
| what one function gives | its real inputs: `record_of()`, `status_of()`, `rooms_of()`, `runtime_data()`, `make_entry()` |
| whether a command reaches a Classic robot | the fake Classic robot |
| what comes from the account or the cloud | the fake cloud |
| what a whole mission does, from the robot's messages on | the replay, with a recording |
| what the entities show for it | the recording played with the platforms set up |
| whether setup, connection, commands and states work together, also when the robot goes off | the simulated home |
| nothing but a client to hand over | `classic_client()`, `prime_client()`, `rest_client()`, `cloud_client()` |

A `MagicMock` answers any name and any argument. A renamed attribute, a wrong argument or a field the robot does not have
passes with it, so it is for what the test does not look at.

## Before you change something

| You want to change … | It is in | Checked by |
|---|---|---|
| what the fake Classic robot answers | `FakeClassicRobot` in [`fake_classic_robot.py`](../../tests/fake_classic_robot.py) | a recording that shows the answer |
| what the fake cloud answers | `FakeIRobotCloud`, `i3plus_cloud` in [`fake_irobot_cloud.py`](../../tests/fake_irobot_cloud.py) | a capture that shows the answer |
| how a recording is played | `Replay`, `PrimeReplay`, `ReplayClock` in [`replay.py`](../../tests/replay.py) | `_play` and the tests in [`test_recorded_missions.py`](../../tests/test_recorded_missions.py) |
| what a simulated robot or the simulated cloud does | the [simulator of roombapy-prime](https://github.com/johnnyh1975/roombapy-prime/tree/main/tools/roombapy_prime_tools/simulator) | its [tests there](https://github.com/johnnyh1975/roombapy-prime/blob/main/tools/tests/test_simulator.py) |
| what an entity shows | the entity | `TestWhatTheTestersSaw`, `TestWhatTheCloudHolds`, `TestNothingChangedUnnoticed` in [`test_entity_values.py`](../../tests/test_entity_values.py) |

## The fake Classic robot

`FakeClassicRobot` is the MQTT client of a real `RoombaClient`. A command is built and checked by roombapy as on a robot and
kept in `commands`; the answer comes back through the method the MQTT read loop calls.

It answers only what a recording shows:

| Command | Answer | Seen in |
|---|---|---|
| `start` from the dock, with or without rooms | the command as `lastCommand`, then `cycle: clean` with `phase: charge`, then `phase: run` with `nMssn` one higher, a start time and a new mission id | j7, j9, i7 and Braava m6, for example [`classic_j9_rooms_one_by_one_with_a_braava.json`](../../tests/fixtures/recordings/classic_j9_rooms_one_by_one_with_a_braava.json) |
| the same on a 600 | without the step with `charge` (`charge_step=False`) | [`classic_600_app_no_position.json`](../../tests/fixtures/recordings/classic_600_app_no_position.json) |
| anything else: `stop`, `dock`, `pause`, `resume`, a start away from the dock | none, the command is only kept | no recording shows one |

A test that needs another answer sends it itself with `report`. Error 224, Smart Map localization failed, is not modelled:
no recording shows the messages around it.

## The fake cloud

`FakeIRobotCloud` answers every request of Home Assistant's shared session. Login, signing, building the requests, parsing the
answers and the coordinator all run for real.

- The answers to the login and to the Classic REST calls are real captures without ids and tokens: the files `irobot_*` in
  [`tests/fixtures/`](../../tests/fixtures/README.md) and those of roombapy-prime.
- Discovery and Gigya have the keys that roombapy-prime's login reads, with made-up values. No capture of them exists, and the
  code marks them SYNTHETIC.
- Anything else gets a 404 and is kept in `unanswered`, so a test can say that nothing unexpected was asked. What a real server
  does with an unknown robot or an expired session is not known here, and a test that relies on it fails instead of passing on
  a guess.

It serves Classic robots only. For Prime, `PrimeReplay` stands in for the robot, the REST client and the account.

## The replay

`Replay` sets a robot up through Home Assistant's own entry manager, with a real roombapy client that never connects. Messages
go in through the method the MQTT read loop calls, so the library merges them and hands them to every callback the setup
registered, in order. `PrimeReplay` does the same for a Prime robot, whose streams read from queues that the replay fills.

| Real | Not real |
|---|---|
| the setup, except for `_phase_connect` | the connection |
| the coordinators, stores and callbacks | what a cloud coordinator fetches, when `cloud_pmaps` is given |
| the platforms named in `platforms` | the others: no entities, only the vacuum's registry entry, so that actions have a target |

**Time.** Every module that reads `time.time()` or `time.monotonic()` reads `ReplayClock`, so a mission of an hour takes
milliseconds and a gate that waits seconds sees them pass. All robots of a test share it. The event loop keeps its own clock:
with `time.monotonic` itself replaced, every `asyncio.sleep` would stand still.

## The simulated home

`roombapy-prime-tools` has 13 simulated robots, iRobot's cloud and AWS IoT with its limits. In
[`test_simulated_home.py`](../../tests/test_simulated_home.py) Roomba+ logs in, connects and sends commands over real connections
on this computer. Nothing outside can be reached.

```bash
pip install roombapy-prime-tools
pytest tests/test_simulated_home.py -n 4
SIMULATED_MISSIONS=all pytest tests/test_simulated_home.py -n 4
```

Without the package the tests are skipped.

| When | What |
|---|---|
| with every pull request | every model gets stuck and is sent home, goes off and comes back; a whole mission of a 980, an i7 and a Max 705, one of each kind |
| at night | a whole mission of every model |

**What it proves:** that the parts work together. It does not prove what a real robot does. The course of a mission is recorded,
other things are documented or assumed, and
[SIMULATORS.md](https://github.com/johnnyh1975/roombapy-prime/blob/main/tools/SIMULATORS.md#what-it-rests-on) says which. When a
recording and a simulated robot differ, the recording is right, and the simulated robot is changed in roombapy-prime.

**Time.** The robots live faster, Home Assistant does not. A mission of five seconds is none for Roomba+
([why](missions.md#a-short-run-that-did-nothing-is-not-a-mission)), so a whole mission takes 35 seconds here. Waiting times of
Roomba+ are shortened with `monkeypatch` or passed with `async_fire_time_changed`.

**Home Assistant** asks a name server itself and keeps its own certificates. The fixture `simulated` leads both to the simulated
home.

## Recorded missions

A recording is a mission as a robot reported it, message by message, with the ids replaced. What a test expects of it comes from
the tester's account and from the robot's own fields: its phases, its mission number, its `initiator`. It never comes from a run
of the code, which would only prove that the code agrees with itself.

- Where the code decides otherwise today, the test is `xfail(strict=True)` with the reason. When a fix makes it pass, the run
  fails until the mark is taken off.
- Several recordings end right after the robot reported `cycle: none`. A robot on its dock repeats its state, so `_play` sends the
  last mission message three more times, 30 s apart. That is the only message a robot did not send.

## What the entities show

A test that gives a sensor a record built for it stays green when the code that writes the record uses another key, and the
entity stays empty. So a recording or a cloud history goes in at one end and the state machine is read at the other.

There are two kinds of these tests, and they say different things:

- `TestWhatTheTestersSaw` and `TestWhatTheCloudHolds` hold what is right: the testers' accounts, the robot's own counters, the
  cloud's figures.
- `TestNothingChangedUnnoticed` holds every value of every platform as it is today, right or wrong. A restructuring changes none.
  A change that is meant is written with the command below and shows in the diff.

```bash
UPDATE_ENTITY_VALUES=1 pytest tests/test_entity_values.py
```
