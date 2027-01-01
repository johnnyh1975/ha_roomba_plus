[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Prime robots

# Prime robots

How the state of a Prime robot gets into Home Assistant, and what happens when it does not.

**Applies to:** Prime robots, unless a rule says otherwise. What the cloud and the robot send, and how a connection is kept, is
described in roombapy-prime, in [docs/protocol](https://github.com/johnnyh1975/roombapy-prime/tree/main/docs/protocol).

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| know where a value comes from | [Four readers](#four-readers) |
| know why a value is old, or an entity unavailable | [The state](#the-state) |
| know why a schedule or a part is not up to date | [What the cloud is asked for](#what-the-cloud-is-asked-for) |
| know why an entity exists or not | [Which controls a robot gets](#which-controls-a-robot-gets) |
| know what a value means, or why a sensor shows none | [What the values mean](#what-the-values-mean) |

Its missions are in [Missions](missions.md#prime), its rooms in [Rooms](rooms.md#on-a-prime-robot), its map in
[Map pictures](map-pictures.md#what-a-prime-map-is-made-of).

## Four readers

All are in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py):

| Coordinator | Reads | How | `data` |
|---|---|---|---|
| `PrimeCoordinator` | the mission's timeline, and refused commands | waits for messages | the last `MissionTimelineReport` |
| `PrimeStatusCoordinator` | the robot's state: battery, dock, settings, firmware | waits for messages | each shadow's reported state, by its name |
| `PrimePartsCoordinator` | the parts, and the mission history | every six hours, and after a mission | the parts, by id |
| `PrimeScheduleCoordinator` | schedules, quiet hours, favorites, room names | every 15 minutes | the schedules, by container |

The first two are apart because their messages have nothing in common. A shadow's state is stored as it came. The
entities read it through the models of roombapy-prime, so a new entity needs no change here.

## Before you change something

| To change … | Where | Tests |
|---|---|---|
| how a message changes the state | `_take_shadow`, `_deep_merge_reported` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py) | `TestDeepMergeReported`, `TestAsyncWatchStatusUpdatesMergeBehavior` in [`test_prime_coordinator.py`](../../tests/test_prime_coordinator.py) |
| what happens when a stream ends | `_async_watch_mission_timeline`, `_async_watch_status_updates` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py) | `TestAsyncWatchMissionTimeline`, `TestAsyncWatchStatusUpdatesRetryBehavior` in [`test_prime_coordinator.py`](../../tests/test_prime_coordinator.py) |
| when a robot counts as unavailable | `PrimeAvailabilityWatcher` in [`availability.py`](../../custom_components/roomba_plus/availability.py) | [`test_availability.py`](../../tests/test_availability.py) |
| what an entity shared with Classic reads | `prime_reported_state` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py) | [`test_recorded_missions.py`](../../tests/test_recorded_missions.py), [`test_schedules.py`](../../tests/test_schedules.py) |
| what a sensor makes of a value | the classes in [`sensor_prime.py`](../../custom_components/roomba_plus/sensor_prime.py) and [`binary_sensor.py`](../../custom_components/roomba_plus/binary_sensor.py) | [`test_sensor_prime.py`](../../tests/test_sensor_prime.py), [`test_binary_sensor.py`](../../tests/test_binary_sensor.py) |
| which controls appear | `get_prime_capability_flags`, `add_prime_entities_when_available` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py) | `TestGetPrimeCapabilityFlags`, `TestDockEntitiesArriveLate`, `TestNothingIsEverRemoved` in [`test_prime_coordinator.py`](../../tests/test_prime_coordinator.py) |

## The state

### A message adds to the state, it does not replace it

A message holds only what the robot sent with it. At the start of a mission that is the mission and little else. So each
message is merged into what is known, at every depth.

A field sent as `null` says "nothing new", not "unknown": the known value stays. An empty list is taken as it is, since
a list can really become empty.

**Tried before:** replacing the shadow with each message. The battery, the pad and the dock became unknown with each start.
With the merge alone the battery still did, because of its `null`.

**Code:** `_deep_merge_reported` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py).

### The state is read once, then followed

Only what changes from now on is sent. So all shadows are read at setup, before the stream starts, and a value that never changes
is there too.

One shadow may be missing. A model does not have it, or the cloud refuses it, and what it holds stays empty. Setup is
tried again later only when none of the eight named ones could be read. The unnamed shadow is read once and not
followed: it holds what the robot can do.

**Seen on:** Roomba 205: the cloud refuses `rw-schedule`. Combo Essential, #265, a Classic robot set up over the cloud:
every status is refused while commands arrive. Only for such a robot a refusal becomes a repair notice.

**Code:** `async_start`, `_note_refused` in `PrimeStatusCoordinator`, [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py).

### After an outage the state is read again

A change that happened while the connection was down is never sent again. While a robot is unavailable, its shadows are read again:
at once, after one minute, and then at growing intervals up to 15 minutes. `rw-constatus` is read first, so a robot that
is still away costs one request. It is applied last, so the entities come back with today's state.

A successful reading also ends an error of the timeline. The robot sends no timeline before its next mission, and would stay
unavailable until then. A watch that began less than 30 seconds ago keeps its error, because a refused one ends
within that time.

**Seen on:** #328: unavailable until the integration was reloaded.

**Code:** `PrimeAvailabilityWatcher` in [`availability.py`](../../custom_components/roomba_plus/availability.py), `async_reread`, `note_connection_works` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py).

### A stream that ends is started again

roombapy-prime reconnects by itself, so its streams never end. If one does, by an error or without, it is started again after
5 seconds, then after twice as long each time, up to 5 minutes. A message sets it back to 5 seconds.

Unloading the entry cancels the streams.

**Tried before:** letting the error end the task. The vacuum stayed on "Cleaning" after the robot had come home, until
Home Assistant was restarted.

**Code:** `_async_watch_mission_timeline`, `_async_watch_status_updates` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py).

### A silent stream raises no error

A stream can stop delivering and look just like a robot with nothing to say. The time of the last message is therefore kept for
each of the four streams: state, timeline, live map, refused commands. One time for all would hide a dead stream behind
a live one.

The refused commands are written to the log, once a minute at most. No robot has sent one so far, so nothing is
built on them. Without the topic prefix from the login they cannot be watched. Live map and timeline
fall silent then too.

**Code:** `note_stream`, `PRIME_STREAMS`, `_async_watch_rejected_commands` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py).

### Shared entities read one translated state

An entity made for both kinds of robot reads the state in the shape a Classic robot sends. `prime_reported_state` builds
it from four shadows: the unnamed one, `ro-configinfo`, `ro-stats`, `ro-currentstate`. Where two have the same field, the
later one counts. A field nobody sent is missing, not guessed.

`ro-configinfo` holds a password hash. Every field whose name sounds like a password, secret or token is left out,
so a new one is as well.

`roomba_reported_state()` is the Classic state and always empty on a Prime robot. A check that reads it alone is
decided before the robot says anything. Use `MissionStatus.now()` or `prime_current_state`.

**Seen on:** the progress stayed unknown through a mission, a room could be skipped while the robot was cleaning, and
cleaning by dirt started with the robot away from its dock.

**Code:** `prime_reported_state`, `prime_current_state` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py), `MissionStatus` in [`mission_status.py`](../../custom_components/roomba_plus/mission_status.py).

## What the cloud is asked for

### One question for all entities

Schedules, parts, favorites and quiet hours are never sent, so they have to be asked for. One coordinator asks, and all entities
read its answer: six schedules are one request, not six. `scripts/check_request_budget.py` watches over this.

| | How often | Why |
|---|---|---|
| schedules, quiet hours, favorites, room names | 15 minutes | a schedule switched off in the app may be the condition of an automation. This is how long it may act on the old value |
| parts | 6 hours, and at the end of a mission | they move only while the robot cleans |
| mission history | 6 hours, and at the end of a mission | [The history is compared, not appended](missions.md#the-history-is-compared-not-appended) |

A schedule read without success keeps the old ones and makes the entities unavailable. Everything read beside the
schedules or the parts must not harm them: when it fails, the old names, favorites and missions stay.

Quiet hours are read where they are written, `/settings/dnd`. The schedules contain them too, but whether a change reaches
that copy is not known.

The list of favorites is changed in place. The buttons were given that very list.

**Seen on:** maintenance values six hours old after a mission; schedule switches that never followed the app.

**Code:** `PrimeScheduleCoordinator`, `PrimePartsCoordinator` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py).

### The first reading comes before the entry is ready

Setup waits for the first reading of the parts before it stores the runtime data. The mission history needs that data, so it is left out
of the first reading, and setup reads it itself right after.

**Tried before:** reading it anyway. It failed without a word, and the last mission was unknown for six hours after each restart.

**Code:** `_async_update_data` of `PrimePartsCoordinator` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py).

## Which controls a robot gets

### Unknown is not absent

`get_prime_capability_flags` returns what the robot (`cap`) and its dock (`dock.cap`) say they can do. An explicit 0 means the
robot lacks it. `None` means nobody has said, and the entity is made: a missing one looks like a broken
integration, one too many does not.

The robot's own abilities are read at setup only. After an update that adds one, the entry has to be reloaded.

**Seen on:** a robot that has nearly everything sends 0 for `binFullDetect` and `matter`.

**Code:** `get_prime_capability_flags` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py).

### A dock's controls are added, never removed

What a dock can do often arrives after the start, or changes when the robot gets another dock. So the controls are looked up again with every
message, and new ones are added. None is removed: an empty dock and one that could not be read look the same.

`dock.known` says whether the robot has recognised its dock at this moment. An explicit false makes no pad controls. It
goes to false now and then and comes back by itself, which costs nothing when nothing is removed.

**Seen on:** an auto-empty dock without part number, `known` false: it got controls to wash and dry pads. Another robot
went to false 15 times in 24,900 messages, mostly right after `dock` was sent, for up to 34 minutes.

**Code:** `add_prime_entities_when_available`, `_dock_reports_itself` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py).

## What the values mean

The rule for all of them: a value whose meaning nobody has confirmed is shown as a number or as unknown. A wrong word
is believed, a number makes people ask.

### A sensor needs its field

Tank, bin and tank level are only made when the robot sends the field, whatever its value: "not there" is an answer, a
missing field is none. The ability to mop does not say that a robot has a tank, its water can be in the dock.

| Field | Says | Does not say |
|---|---|---|
| `tankPresent` | the robot's own tank | anything about the dock's two tanks. A 405 without a tank of its own sends true all the time |
| `dock.tankLvl` | how full the dock's clean water is | sent by one dock of two (`fwVer` 24, not 20) |
| `dock.error` | 650 clean water missing, 653 grey water missing, 450 refill tank missing | there is no field for "the dock's tank is in" |
| `detectedPad` | whether the plate is on: `padPlate` or `noPad` | which of two pads is missing, or whether there is a cloth on the plate |

`noPad` is also sent as `NoPad`. The other pad types are in the app's list and no robot has sent one yet.

**Seen on:** a 405, whose two pads were taken off and put back one by one; a robot that went from `noPad` to `padPlate` when
the bare plate was clicked in.

**Code:** `_prime_reports_tank`, `_prime_reports_bin_presence` in [`binary_sensor.py`](../../custom_components/roomba_plus/binary_sensor.py), `PrimeDetectedPadSensor`, `PrimeDockTankLevelSensor` in [`sensor_prime.py`](../../custom_components/roomba_plus/sensor_prime.py).

### The dock has a state for each of its jobs

`dock.state`, `dock.pwState` (washing) and `dock.pdState` (drying) use the numbers of one list, `DockState` of
roombapy-prime. A dock the robot does not recognise (`known` false) sends no state, and the sensor says "not reported"
instead of unknown.

671 is not in the list. It was seen as `pwState` with the clean water tank taken out, and with it empty. It went back to
601 when the tank was in. So the text says "check the tanks" and not which. An error 671 of the robot is something else:
the same number in another field has another meaning.

**Code:** `_dock_state_label`, `_FIELD_OBSERVED_DOCK_STATE_SLUGS` in [`sensor_prime.py`](../../custom_components/roomba_plus/sensor_prime.py).

### The cleaning mode is read from one field and set with other numbers

`cleanMissionStatus.operatingMode` is 2 for vacuuming, 4 for mopping and 6 for both at once. It is the only field that
tells the two halves of a mission apart, `cycle` stays `clean` through both. In a command the same name takes other
numbers: 32 for both at once, 512 for one after the other. In the dock the field describes the last or the next mission, so the sensor
is unknown there.

**Seen on:** a Combo, in the dock, vacuuming, and in the mopping half of a schedule.

**Code:** `PrimeCleaningModeSensor` in [`sensor_prime.py`](../../custom_components/roomba_plus/sensor_prime.py).

### An error is a number with iRobot's words beside it

The state of the error sensor is the number, the words are attributes, from
[the robot's own app](classic-robots.md#the-robots-own-app-has-the-word). Classic's words do not fit: 46 is "Low battery"
there, and a Prime robot sent it when it was stuck at 55 % battery.

The robot keeps the last error after a mission. So the sensor shows none while no mission runs and the robot rests.

A refused start leaves the error at 0 and puts its numbers in `condNotReady`. Both fields are read for
[the four errors that keep it from starting](classic-robots.md#four-errors-keep-a-prime-robot-from-starting). Roomba+ says so and
still sends the command. The app locks its buttons instead, and a drying it has started cannot be stopped there.

**Code:** `PrimeErrorSensor` in [`sensor_prime.py`](../../custom_components/roomba_plus/sensor_prime.py), `PrimeStartBlockedSensor` in [`binary_sensor.py`](../../custom_components/roomba_plus/binary_sensor.py), `prime_blocking_faults` in [`mission_rules.py`](../../custom_components/roomba_plus/mission_rules.py).

### Readiness above 10 is read like Classic

A Prime robot refuses a start without a word, and `notReady` is the reason. A number above 10 is
[looked up in the table of the Classic robots](classic-robots.md#readiness-is-looked-up-never-calculated). One that is not in it is
"unrecognized".

Both readings stay as attributes, and each change is kept for the diagnostics with what the robot was doing:
only the number 22 has been seen with a known reason.

**Tried before:** the number as the index of the state. 22 then read "Map version mismatch".

**Seen on:** 775 Combo, #288: 22 came twice, each time exactly while the robot was lifted (`kidnap` in the timeline), and went
when it stood again. In the table 22 is the gyro.

**Code:** `PrimeReadinessSensor`, `readiness_readings`, `readiness_observation` in [`sensor_prime.py`](../../custom_components/roomba_plus/sensor_prime.py).

### A robot that charges is not cleaning

A robot can freeze in `run`: it sends its battery level and nothing else, and drops every command, the app's too. Only
switching it off and on helps. The sign is a rising battery in `run`, and the status then says "not responding". Not in the first ten
minutes of a run: after charging in the middle of a mission, the level still rises for a moment.

`charge` during a mission has its own state, "charging mid-mission". As plain charging it looked like the end.

**Seen on:** a robot that stood in `run` with error 48 for 61 hours while its battery went from 75 to 96 %. Another time
`charge` turned to `run` at 37 % and the next levels were 37 and 40.

**Code:** `PrimePhaseSensor` in [`sensor_prime.py`](../../custom_components/roomba_plus/sensor_prime.py).

### Who started a mission, and who sent the last command

`cleanMissionStatus.initiator` says who started the mission, as on Classic. `lastCommand.initiator` belongs to the last command, and
the two can differ: a mission from the cloud, then "stop drying" from the app. The state is the first, the second is an
attribute.

**Code:** `PrimeJobInitiatorSensor` in [`sensor_prime.py`](../../custom_components/roomba_plus/sensor_prime.py).

### Three connections, three sensors

| Sensor | Whose connection |
|---|---|
| `PrimeConnectionHealthSensor` | Roomba+ to the cloud |
| `PrimeRobotConnectivitySensor` | the robot to the cloud, as the robot says |
| `PrimeStreamSeenSensor` | none: the time of [the last message of a stream](#a-silent-stream-raises-no-error) |

The first two can contradict each other, and both be right.

### A runtime that cannot be true is hidden

Some robots count from a start that is far too high. `prime_runtime_hours` rejects such a value, and the sensor hides itself, because it
would stay unknown for good. It only shows again what it has hidden itself: a mark in the entity registry says so.
What the user hides or shows is left alone.

**Seen on:** a robot 497,000 hours ahead that counted each minute correctly.

**Code:** `PrimeRuntimeHoursSensor` in [`sensor_prime.py`](../../custom_components/roomba_plus/sensor_prime.py), `prime_runtime_hours` in [`const.py`](../../custom_components/roomba_plus/const.py).

---

[Development](README.md) · [Classic robots](classic-robots.md) · [Missions](missions.md) · [Documentation home](../README.md)
