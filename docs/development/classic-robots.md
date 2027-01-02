[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Classic robots

# Classic robots

What the messages of a Classic robot mean, and which of its fields cannot be taken at their word.

**Applies to:** Classic robots, unless a rule says otherwise. What Prime robots send is described in roombapy-prime, in
[docs/protocol](https://github.com/johnnyh1975/roombapy-prime/tree/main/docs/protocol).

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| know what a phase means | [Phases](#phases) |
| know what a number means: readiness, room event, cleaning mode | [Numbers](#numbers) |
| know what a robot can do | [What a robot can do](#what-a-robot-can-do) |
| know whose words an error is shown in | [Error texts](#error-texts) |
| use the robot object of roombapy-prime | [One connection, two objects](#one-connection-two-objects) |

The names and numbers here come from three places: recorded messages, the iRobot apps, and the firmware of i7, i8 and
j9. Where they disagree, a recording wins.

## Before you change something

| To change … | Where | Tests |
|---|---|---|
| what a phase means for the vacuum | `PHASE_TO_ACTIVITY`, `PHASE_LABELS` in [`const.py`](../../custom_components/roomba_plus/const.py) | `TestThePhaseSetHasOneSource`, `TestThePhaseSetsAgreeAcrossModules` in [`test_const.py`](../../tests/test_const.py) |
| what a refusal to start means | `READINESS_WIRE_TO_INDEX`, `decode_not_ready` in [`const.py`](../../custom_components/roomba_plus/const.py) | `TestReadinessStateDecoding` in [`test_sensor_helpers.py`](../../tests/test_sensor_helpers.py) |
| whose error text is shown | `get_localized_error_entry` in [`const.py`](../../custom_components/roomba_plus/const.py) | `TestTheRobotsOwnAppSpeaks`, `TestOurTextWhereTheAppPointsToAGuide` in [`test_const.py`](../../tests/test_const.py) |
| who has a Clean Base | `has_clean_base` in [`const.py`](../../custom_components/roomba_plus/const.py) | `TestHasCleanBase` in [`test_const.py`](../../tests/test_const.py) |
| who has carpet boost | `has_carpet_boost` in [`const.py`](../../custom_components/roomba_plus/const.py) | `TestTheCapabilityBlockDecidesCarpetBoost` in [`test_const.py`](../../tests/test_const.py) |
| the robot object of roombapy-prime | `async_add_robot` in [`classic_home.py`](../../custom_components/roomba_plus/classic_home.py) | [`test_classic_home.py`](../../tests/test_classic_home.py) |
| when a robot in its dock is disconnected | `DockSleep` in [`dock_sleep.py`](../../custom_components/roomba_plus/dock_sleep.py) | [`test_dock_sleep.py`](../../tests/test_dock_sleep.py) |
| battery and part figures of a series | `ROBOT_PROFILES` in [`const.py`](../../custom_components/roomba_plus/const.py) | `TestGetRobotProfile`, `TestAnRSkuIsTheSeriesAfterTheR` in [`test_const.py`](../../tests/test_const.py) |

## Phases

`cleanMissionStatus.phase` says what the robot does.

| Phase | Meaning | The vacuum shows |
|---|---|---|
| `run` | cleans | cleaning |
| `hmMidMsn` | drives to the dock in the middle of a mission | cleaning |
| `hmPostMsn`, `hmUsrDock` | drives to the dock at the end, or because the user said so | returning |
| `charge` | in the dock | docked |
| `evac` | the Clean Base empties its bin | returning |
| `padWash` | the dock washes the pad | docked |
| `stuck` | cannot go on | error |
| `stop` | stopped | idle |

When a mission starts and ends is not decided by the phase alone: see [Missions](missions.md#start-and-end).

### A phase nobody has seen is not guessed

With an unknown phase a Classic vacuum shows an error, and the log names the phase. A guessed one would be wrong without a sign.
On Prime the [timeline](vacuum.md#on-prime-the-phase-comes-before-the-timeline) is asked instead.
So a phase goes into the table when a robot has sent it. For Prime there is an exception: `room`, `zone` and
`refill` were seen before the list in the firmware was read, and the other names of that list are taken from it.
They are marked **ASSUMED** in the code.

**Code:** `PHASE_TO_ACTIVITY` in [`const.py`](../../custom_components/roomba_plus/const.py).

### Each question has its own set of phases

"In the dock", "charging", "driving home" and "over" are different questions with different answers. Each has one set
with a name in [`const.py`](../../custom_components/roomba_plus/const.py), and no module has its own.

`evac` belongs to cleaning, although the app does not count it as running: robots with a Clean Base empty their
bin in the middle of a mission. `padWash`, `padDry` and `refill` are neither cleaning nor an end. They are work at the
dock (`DOCK_TASK_PHASES`).

**Tried before:** `evac` as an end. The map was erased in the middle of the mission.

**Code:** `CLEANING_PHASES`, `DOCKED_PHASES`, `DRIVE_HOME_PHASES` in [`const.py`](../../custom_components/roomba_plus/const.py).

### A silent robot in the middle of a run

A robot that cleans sends several messages a minute. Five minutes without one while the phase is `run` are reported: a sensor, a notice under
Repairs with the last phase, the length of the silence and whether the robot had its own connection to iRobot, and an
event for automations.

| Not reported | Why |
|---|---|
| the first seven minutes of a mission | on its way from the dock a robot can lose its Wi-Fi for a while |
| the first seven minutes after `run` came back | the same after charging. The mission's own start is hours old by then |
| before the first message | nothing is known yet |

**Tried before:** `stuck` and `pause` as well. A robot that does not move sends little, and every mission with a stuck
robot raised the alarm.

**Code:** `RoombaMqttStale` in [`binary_sensor.py`](../../custom_components/roomba_plus/binary_sensor.py), `MQTT_WATCHDOG_SECONDS` in [`const.py`](../../custom_components/roomba_plus/const.py).

## A robot sleeps only without a connection

Some robots stay awake in their dock, lights on, for as long as somebody is connected to them. roombapy always keeps the
connection, so an option closes it while the robot rests (`sleep_in_dock`, off by default). With the option off nothing here runs.

| | |
|---|---|
| Disconnected | in the dock (`charge`) without an open mission, no map work, no start waiting, no recording running, no cleaning of its own schedule near |
| Not before | five minutes after the setup or a command, ten after a mission |
| A look | every five minutes: connect, wait until it has told its mission and is quiet for five seconds (`signal` does not count), disconnect |
| Connected at once | for a command or a setting, for a start that waits, two minutes before its own schedule |
| A robot that does not answer | asked again every minute; its live entities are unavailable after one |

**Disconnecting is no outage.** roombapy reports no change of the connection when it is told to disconnect, so the entities stay
available with the last state. It reports nothing either when a new connection fails: `tell_unreachable` does.

**What is decided by the state needs a new one.** Somebody may have started the robot by its button since the last look.
`async_know_state` connects before a start and before sending it home, and waits up to ten seconds for the state.

**The price:** a start by button or app is seen up to five minutes late, and a 900-series lacks the beginning of its path. A mission shorter
than that can be missed.

**Tried before:** the option `continuous: false` of roombapy 1. It connected anew every few seconds without ever disconnecting, and ended for good
at the first failure. A stored value is therefore not taken over.

**Seen on:** Home Assistant core #191352 (676), #190847 (e5) and PR #194623 (896). **Assumed:** that five minutes are enough sleep for the others.

**Code:** `DockSleep`, `WakingClient` in [`dock_sleep.py`](../../custom_components/roomba_plus/dock_sleep.py).

## Two repairs to roombapy

roombapy 2.0.2 needs two corrections, which `mqtt_session.py` adds for as long as the installed version lacks them:

1. **A failed connection is closed.** A robot takes one local connection at a time. An attempt that was given up stayed open and kept the place the next
   one needed.
2. **A missing answer to the subscription is no failure.** Firmware 3.5 (671, 675, 694) never answers it and sends its state all the same.
   Otherwise the connection would end after ten seconds, each time.

They hold for the whole process, also for Home Assistant's own Roomba integration: Python loads roombapy once. When the oldest supported Home
Assistant brings a roombapy with both, the module can go.

**Seen on:** #230, #265.

**Code:** `ensure_installed`, `ClosingClient` in [`mqtt_session.py`](../../custom_components/roomba_plus/mqtt_session.py).

## Numbers

### Readiness is looked up, never calculated

`cleanMissionStatus.notReady` says why the robot would not start: 0 for ready, else a number. It is one reason and not a
bit mask. Which state it stands for is a table in the firmware without any order. The table is the same in the i7 and
the j9, and the app has one for all robots.

A number that is not in the table is shown as a number. A wrong name would send the user to the wrong part.

| Number | Meaning |
|---|---|
| 15 | the battery is too low |
| 16 | the bin is full |
| 39, then 68 | saves its map and [loads it again](waiting-starts.md#docked-is-not-ready) |
| 67 | the camera board has failed |
| 69 | off the dock |
| 99 | the robot has no number for its reason |

**Tried before:** a bit mask, where a lapsed subscription (66) read as a map update; and an offset of three as in the
app, where 68 read as "off dock" on robots that stood in it.

**Seen on:** i7+, s9+, i3 and i3+; the table was read from the firmware of j9 and i7.

**Code:** `READINESS_WIRE_TO_INDEX` in [`const.py`](../../custom_components/roomba_plus/const.py).

### A room event says how a room ended

The cloud's record of a mission has an event for each room, with a `status`:

| Status | Meaning | Room finished | A pass done | Nothing more to come |
|---|---|---|---|---|
| 0 | the last pass is done | yes | yes | yes |
| 1 | a pass is done, more follow | no | yes | no |
| 3 | closed, finished or not | not known | no | yes |
| 4 | the robot was lifted | no | no | no |
| 5 | was open when the mission ended | no | no | yes |
| 6 | was open when the mission ended | yes, **assumed** | no | yes |
| 7, 8 | skipped | no | no | yes |

The three questions on the right have a set each and must not be mixed up. With "a pass done" in place of
"finished", a mission would end after its first room.

6 counts as finished since the last room of a mission can be clean while its event is still open. How often that is so
is not known.

A room also counts only when at least a tenth of its floor was cleaned: a robot in front of a closed door cleans the
strip before it, and the event says "finished".

**Seen on:** i7+: a skipped room ended on 3. Closed door: 4 of 106 sq ft. The other numbers are from the firmware of
i7 and j9 and from the app.

**Code:** `ROOM_EVENT_DONE_STATUSES`, `ROOM_EVENT_CLOSED_AT_END_STATUSES`, `ROOM_EVENT_PASS_DONE_STATUSES`,
`MIN_CLEANED_ROOM_SHARE` in [`const.py`](../../custom_components/roomba_plus/const.py), `RegionReport` in [`mission_timeline.py`](../../custom_components/roomba_plus/mission_timeline.py).

### The cleaning mode is a bit mask

| `operatingMode` | Meaning |
|---|---|
| 1 | drives without cleaning |
| 2 | vacuums |
| 4 | mops |
| 6 | does both (Classic) |
| 32 | does both (Prime) |
| 512 | vacuums first, then mops |

The number means the same in a command and in a message: what is asked for, and what is going on. While the robot
drives to the next room it reports 1 and nothing else, which
[tells a change of room](rooms.md#a-drive-that-ends-is-a-room-change). A Braava jet m6 never reports 1, and a Prime
robot sends an event for the drive instead.

"Both" differs: 6 was recorded from the app on a Classic robot, 32 is what a Prime robot accepts. The number decides
whether water goes on the floor, so each generation gets the one seen on it.

`cap.oMode` has the same bits and says what the robot can do. A robot that does not report it is offered every mode, and so
is a Combo Essential, which reports 32 alone. A Braava jet m6 reports 4 and is offered *mop* only.

**Seen on:** s9+, i3, i7 and j9.

**Code:** `CLEANING_MODES_CLASSIC`, `CLEANING_MODES_PRIME`, `cleaning_modes_available` in [`const.py`](../../custom_components/roomba_plus/const.py).

### The cleaned area counts in hundreds

`bbrun.sqft` is in units of 100 square feet. As square feet a 980 would clean 0.4 m² in an hour; times 100 it is 40. The
Classic app does the same.

**Code:** `BBRUN_SQFT_SCALE` in [`const.py`](../../custom_components/roomba_plus/const.py).

### The running time stands in one of two places

A 900-series reports its hours in `bbrun.hr`, i, s and j in `runtimeStats.hr`. Whoever stores or compares hours reads
them through `lifetime_hours`. Else a part is reset on one meter and read on the other.

A Prime robot's hours are believed only up to the time it was switched on: a Roomba Plus 410 reported 497,874 hours of
running and 476 switched on.

**Seen on:** j7+, j9+: a reset filter showed 0 of its 46 hours.

**Code:** `lifetime_hours` in [`robot_counters.py`](../../custom_components/roomba_plus/robot_counters.py), `prime_runtime_hours` in [`const.py`](../../custom_components/roomba_plus/const.py).

### The battery's capacity is scaled on a 900

`bbchg3.estCap` is in mAh. Only a 900-series sends 3.73 times that with a lithium battery and 1.87 times with a nickel
one. Its counter of nickel charges tells which one is in it: above zero it is nickel, whatever was there before.

**Code:** `estcap_to_mah` in [`const.py`](../../custom_components/roomba_plus/const.py), `active_charges` in [`robot_counters.py`](../../custom_components/roomba_plus/robot_counters.py).

## What a robot can do

### A declared ability is not a working one

| Field | Looks like | But |
|---|---|---|
| `cap.pose` | sends its position | i7 and s9+ declare it and never send one. `reports_local_pose` looks whether one came |
| `carpetBoost`, `vacHigh` | has carpet boost | i7, i3 and even a Braava report them and ignore a change. `cap.carpetBoost` must be 1; the two fields count only on a robot without any `cap` |
| a pad field | is a Braava | a Combo has a pad and brushes. The part number decides: `is_braava` |

**Code:** `reports_local_pose`, `has_carpet_boost`, `is_mop`, `is_braava` in [`const.py`](../../custom_components/roomba_plus/const.py).

### A Clean Base is known by its firmware or part number

A plain dock also sends a `dock.state`, a number that can be 300, or every field empty. So the state proves nothing. A
Clean Base sends its firmware version or its part number.

It can also fall silent and send every field empty, just like a plain dock. So a dock that once answered as a Clean
Base stays one while it is silent (`CLEAN_BASE_SEEN_KEY`, which Roomba+ adds to the state).

**Tried before:** any number, then a state in the 300s. Robots on a plain dock had a bag to replace.

**Seen on:** #249, #285, #286; a j7+ whose Clean Base was silent before a mission.

**Code:** `RobotDock` in [`robot_parts.py`](../../custom_components/roomba_plus/robot_parts.py), `has_clean_base` in [`const.py`](../../custom_components/roomba_plus/const.py).

### The series is the first character of the part number

`i755840` is an i-series. "R" is no series: the digit after it is, so `R980040` is a 900. A series without a profile
gets none, and what needs it uses the general figures.

**Code:** `get_robot_profile`, `ROBOT_PROFILES` in [`const.py`](../../custom_components/roomba_plus/const.py).

## Error texts

**Applies to:** Classic and Prime robots.

### The robot's own app has the word

The two iRobot apps give the same number different meanings: 6 is about cleaning the cliff sensors in one and about
being stuck near a cliff in the other. So a robot's error is looked up in the app of its generation. The texts come
from roombapy-prime.

| | First | Then | Last |
|---|---|---|---|
| Classic | ours (101 to 121) | the Classic app, its dock texts | the Prime app |
| Prime | the Prime app | ours | the Classic app |

Ours are only there where the app says nothing useful and iRobot's help page for the number does:

- the battery and charging errors 101 to 121, for which the app only names a charging error;
- the errors for which the app points to a guide that Home Assistant does not have. The title stays the app's, so
  the state of the sensor does not change.

Each of ours names its source, and a test asks for it. The other app only answers for numbers the own one lacks.

**Tried before:** the Prime texts for every robot. A j7 was told to clean a brush it does not have.

**Code:** `get_localized_error_entry`, `ERROR_CATALOGUE`, `GUIDE_ERROR_CATALOGUE` in [`const.py`](../../custom_components/roomba_plus/const.py).

### Four errors keep a Prime robot from starting

**Applies to:** Prime.

| Error | Meaning | Still possible |
|---|---|---|
| 234 | the plate is on, but no cloth | vacuuming |
| 286 | the robot is not on the floor | nothing |
| 287 | the plate is on | mopping |
| 290 | the plate is off | vacuuming |

The severity of an error (`PRIME_ERROR_SEVERITY`) is iRobot's own. A number other than 0 beside it says that something
is still possible; which bit means what is not known.

**Code:** `PRIME_BLOCKING_FAULTS`, `PRIME_ERROR_SEVERITY` in [`const.py`](../../custom_components/roomba_plus/const.py).

---

[Development](README.md) · [Missions](missions.md) · [Maintenance](maintenance.md) · [Documentation home](../README.md)

## One connection, two objects

A Classic robot takes only one local connection. Roomba+ makes it with roombapy and keeps the client in `roomba` of its runtime data.
Over the same client works the robot object of roombapy-prime, `classic_robot`, out of a `Home`. It never connects or
disconnects itself. The `Home` has the iRobot account as soon as Roomba+ has logged in, for the names of rooms and the version of the map.

| What | Through |
|---|---|
| the robot's own schedules | `classic_robot` |
| state, commands, settings | `roomba` |

**Applies to:** every robot on the local network. The object is there from the end of the setup to the unload. A robot that sleeps in its
dock has no connection, so whoever uses the object wakes it first, as `_robot_of` does.

**Code:** `async_add_robot`, `async_classic_robot` in [`classic_home.py`](../../custom_components/roomba_plus/classic_home.py), `_robot_of` in [`schedule_actions.py`](../../custom_components/roomba_plus/schedule_actions.py).
