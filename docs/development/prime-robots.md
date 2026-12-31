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
decided before the robot says anything. Use `prime_current_state` or `prime_mission_cycle`.

**Seen on:** the progress stayed unknown through a mission, a room could be skipped while the robot was cleaning, and
cleaning by dirt started with the robot away from its dock.

**Code:** `prime_reported_state`, `prime_current_state`, `prime_mission_cycle` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py).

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

---

[Development](README.md) · [Classic robots](classic-robots.md) · [Missions](missions.md) · [Documentation home](../README.md)
