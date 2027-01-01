[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Rooms

# Rooms during a mission

How Roomba+ knows which room the robot is in, when a room is done, and how long it takes.

**Applies to:** Classic robots, unless a rule says otherwise. A Prime robot names its room itself, see
[On a Prime robot](#on-a-prime-robot).

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| see what a robot really sends | [One mission, room by room](#one-mission-room-by-room) |
| know why the wrong room is shown | [The next room](#the-next-room) |
| know which rooms a mission is planned to clean | [The plan](#the-plan) |
| know why a room is or is not recorded as cleaned | [Which rooms were cleaned](#which-rooms-were-cleaned) |
| know where the time of a room comes from | [How long a room takes](#how-long-a-room-takes) |
| know how the percentage and the time left are made | [Progress and the time left](#progress-and-the-time-left) |
| know how a Prime robot's room gets here | [On a Prime robot](#on-a-prime-robot) |

Which rooms a stored mission names is in [Missions](missions.md#rooms-asked-for-and-rooms-cleaned-are-kept-apart).
How a 900-series robot gets rooms at all is in
[How a 900-series finds its rooms](../explanations/how-rooms-are-found.md).

## How it works

A Classic robot does not say which room it is in. It gets a plan with the start command: the rooms, in
order. Roomba+ shows the first one and moves on when a message says that the robot has left it. There are
three such signs:

```mermaid
flowchart LR
    A["A message"] --> B{"Does its position<br/>lie in a room?"}
    B -- yes --> P["Show that room"]
    B -- no --> C{"Has a drive ended?"}
    C -- yes --> N["Show the next<br/>room of the plan"]
    C -- no --> D{"Is it a phase<br/>between rooms?"}
    D -- "yes, after half the<br/>expected time" --> N
    D -- no --> S["Keep the room"]
```

| Step | Where |
|---|---|
| Build the plan, with a time for each room | [`room_plan.py`](../../custom_components/roomba_plus/room_plan.py) |
| Read drives and phases, move on | [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py) |
| Turn positions into rooms | [`position_room.py`](../../custom_components/roomba_plus/position_room.py) |
| Hold the plan and the room shown | [`mission_timer_store.py`](../../custom_components/roomba_plus/mission_timer_store.py) |
| Learn how long rooms take | [`room_times.py`](../../custom_components/roomba_plus/room_times.py) |

### One mission, room by room

A j7 cleans four rooms on a schedule, from [`classic_j7_clean_base_scheduled.json`](../../tests/fixtures/recordings/classic_j7_clean_base_scheduled.json). `mode` is
`operatingMode`: 2 is vacuuming, bit 0 (1) is driving. `t` is in seconds.

| `t` | The robot sends | What Roomba+ makes of it |
|---|---|---|
| 904 | `run`, mode 0 | backs off the dock; the first room, Room 13, is shown |
| 920 | mode 1 | a drive 16 seconds after the start: it comes from the dock |
| 994 | mode 2 | the drive ends; no room was worked in before, so Room 13 stays |
| 1084, 1087 | mode 1, then 2 | a drive has ended: Room 13 is done, Room 9 is shown |
| 1150, 1163 | mode 1, then 2 | Room 9 is done, Room 12 is shown |
| 1220, 1225 | mode 1, then 2 | Room 12 is done, Room 2 is shown |
| 1345 to 2338 | four more drives | nothing: Room 2 is the last one of the plan |
| 2342 | `hmPostMsn`, mode 1 | drives home by itself |
| 2541 | the mission is over | Room 2 is done |

The drive at 1084 took 3 seconds and the one at 1345 took 23: how long a drive takes does not tell what
it was. The drives also show the limit of this way: more drives ended than there are rooms. With an iRobot
account the cloud's timeline puts the record right some minutes later.

## Before you change something

| To change … | Function | Tests | A recording that shows it |
|---|---|---|---|
| when a drive moves the room on | `_note_driving`, `_advance_room_on_drive_end` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py) | `TestTravelEdgeDrivenThroughTheCallback`, `TestDrivesThatAreNoRoomChange` in [`test_callbacks.py`](../../tests/test_callbacks.py) | [j7, by schedule](../../tests/fixtures/recordings/classic_j7_clean_base_scheduled.json) |
| when a phase moves the room on | `_room_transition_confidence_ok` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py) | `TestDrivesThatAreNoRoomChange` in [`test_callbacks.py`](../../tests/test_callbacks.py) | |
| how a position becomes a room | `PositionRoomTracker` in [`position_room.py`](../../custom_components/roomba_plus/position_room.py) | `TestRoomFromThePosition` in [`test_callbacks.py`](../../tests/test_callbacks.py), [`test_position_room.py`](../../tests/test_position_room.py) | |
| when drives are ignored | `check` in [`travel_rooms.py`](../../custom_components/roomba_plus/travel_rooms.py) | `TestDrivesInsideARoomOnARobotWhoseTravelSignalDoesNotMatch` in [`test_callbacks.py`](../../tests/test_callbacks.py), [`test_travel_rooms.py`](../../tests/test_travel_rooms.py) | |
| which rooms are recorded as cleaned | `_observed_rooms` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py) | `TestAReachedRoomIsNotACleanedRoom`, `TestRoomsThatAreGuesses` in [`test_callbacks.py`](../../tests/test_callbacks.py) | [j7, a room it could not reach](../../tests/fixtures/recordings/classic_j7_clean_base_rooms_path_blocked_recharge_b4.json) |
| the event for the last room | `_complete_the_last_room` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py) | `TestTheLastRoomCompletes` in [`test_callbacks.py`](../../tests/test_callbacks.py) | [j7, rooms one by one](../../tests/fixtures/recordings/classic_j7_clean_base_rooms_one_by_one_rc3.json) |
| when a mission gets a new plan | `update_room_progress` in [`room_plan.py`](../../custom_components/roomba_plus/room_plan.py) | `TestANewStartDuringTheMissionIsANewPlan` in [`test_mission_timer_store.py`](../../tests/test_mission_timer_store.py), [`test_room_plan.py`](../../tests/test_room_plan.py) | |
| how the path is turned onto the rooms | `PathTurnLearner` in [`position_room.py`](../../custom_components/roomba_plus/position_room.py) | [`test_position_room.py`](../../tests/test_position_room.py) | |
| how long the mission has run | `on_phase_run`, `effective_elapsed_min` in [`mission_timer_store.py`](../../custom_components/roomba_plus/mission_timer_store.py) | `TestElapsedTimeSurvivesAQuietRobot`, `TestTheTimeAMissionStandsStill` in [`test_mission_timer_store.py`](../../tests/test_mission_timer_store.py) | |
| how long a room should take | `_estimates_for` in [`room_plan.py`](../../custom_components/roomba_plus/room_plan.py), `_compute_room_time_estimates` in [`sensor_rooms.py`](../../custom_components/roomba_plus/sensor_rooms.py) | `TestTheMissionsEstimate` in [`test_room_plan.py`](../../tests/test_room_plan.py), `TestTheEstimatesUseThem` in [`test_room_times.py`](../../tests/test_room_times.py) | |
| the percentage | `native_value` of `RoombaMissionProgress` in [`sensor_rooms.py`](../../custom_components/roomba_plus/sensor_rooms.py) | `TestProgressWithEstimates`, `TestAFinishedMissionReadsOneHundred`, `TestARechargeIsNotProgress` in [`test_sensor_rooms.py`](../../tests/test_sensor_rooms.py) | |
| the room shown and the time left | `_resolve_smart_tier_room_state` in [`sensor_rooms.py`](../../custom_components/roomba_plus/sensor_rooms.py) | `TestTheCurrentRoomFromThePosition`, `TestTheCountdownUsesTheObservedRoom` in [`test_sensor_rooms.py`](../../tests/test_sensor_rooms.py) | |
| which missions teach | `_nothing_reason`, `_timeline_rooms` in [`room_times.py`](../../custom_components/roomba_plus/room_times.py) | `TestWhyARoomTaughtNothing`, `TestOneMissionOutAndBack` in [`test_room_times.py`](../../tests/test_room_times.py) | |
| what a room teaches | `_remember_measured_room_time` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py), `remember` in [`room_times.py`](../../custom_components/roomba_plus/room_times.py) | `TestMeasuredRoomTimesAverage` in [`test_callbacks.py`](../../tests/test_callbacks.py), [`test_room_times.py`](../../tests/test_room_times.py) | |

Then run [`tests/test_recorded_missions.py`](../../tests/test_recorded_missions.py) and [`tests/test_entity_values.py`](../../tests/test_entity_values.py):
they play the recordings through the real integration. The second shows each entity value your change
moves.

## The plan

### A command without rooms is a plan too

It means the whole home. It has to replace the plan before it: if Roomba+ missed the end of the last
mission, that mission's rooms would otherwise be shown for this one.

**Code:** `_set_plan` in [`room_plan.py`](../../custom_components/roomba_plus/room_plan.py).

### A new start during the mission is a new plan

A robot that gets a start command while it cleans begins again with the first of the new rooms, and the
mission goes on. Roomba+ does the same: new rooms, new times, the run time stays. The stored mission names
the rooms of the new command as the ones asked for.

Only a `start` counts, since `find`, `dock` and `stop` are commands as well and name no rooms. After a
restart of Home Assistant the stored plan stands: the command found then is the one it was made from.

**Seen on:** i7+: six rooms sent nine seconds after two; j7+, #286: the record named a room of the command
before.

**Code:** `update_room_progress` in [`room_plan.py`](../../custom_components/roomba_plus/room_plan.py), `set_mission_plan` in [`mission_timer_store.py`](../../custom_components/roomba_plus/mission_timer_store.py).

### A message without rooms does not end the plan

The planned order is read from the command in the robot's state. Between two rooms, robots with the lewis
firmware can send a command without rooms for a moment, and while the cloud's rooms are read anew, a name can
be missing. The plan stored at the start is used then, whole: with one room fewer, the percentage and the time
left would jump in the middle of the mission.

A Prime robot's plan is always the stored one.

**Code:** `_get_planned_room_order` in [`sensor_rooms.py`](../../custom_components/roomba_plus/sensor_rooms.py).

## The next room

### The position decides where there is one

A position that lies in a room says where the robot is. Drives and phases only say that something
changed, and the plan guesses to what. So while positions arrive that lie in a room, only they move the
room, in whatever order the robot takes.

A room counts after 15 seconds in it with at least 3 positions: driving through a hall does not change the
room. A position outside every room changes nothing. After 60 seconds without a position in a room, drives
and phases decide again.

**Code:** `PositionRoomTracker` in [`position_room.py`](../../custom_components/roomba_plus/position_room.py), `_apply_position_room` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py).

### The path shows how the map is turned

A Smart Map robot answers in the frame of its own map, which can be turned against the cloud's rooms by a
quarter, a half or three quarters. The header of the saved map names a turn, but on two of three robots
whose owners checked, it was wrong.

So each position is tried at every angle, and the angle that puts most of them in a room wins. It must have
at least 300 positions of this map to go by, half of them in a room, and 1.5 times as many as the angle in
force. Until then the header counts. A map turned in the iRobot app gets a new header and starts afresh.

The option **Align the path with the rooms** set to a fixed angle beats both.

**Seen on:** i7+: the header said -90, 0 was right, and positions in no room fell from 1,413 to 140; j7+: 180
instead of 0; another i7+: the header was right.

**Code:** `PathTurnLearner`, `in_room_by_turn`, `auto_position_turn` in [`position_room.py`](../../custom_components/roomba_plus/position_room.py).

### A drive that ends is a room change

Bit 0 of `operatingMode` says that the robot drives. It has left a room when three things hold:

1. The drive has **ended**. The robot is in the new room only then.
2. It had **worked** before the drive: `run` without the bit, and not in the very message that ended the
   drive before.
3. It had been in the room for at least 60 seconds. A drive that ends sooner stays within the room.

The bit is read whatever the phase, because a robot drives during `run`.

**Tried before:** how long the drive took. One drive from room to room took 3.8 seconds, and one from the
dock 17.7: a limit of 6 seconds was wrong both times. On the i4 of issue #257, drives within the kitchen took
as long as those between rooms.

**Seen on:** i7+, S9+, i4. The 60 seconds are **Assumed**: nobody has timed a drive within a room against
them.

**Code:** `_evaluate_travel_edge`, `_note_driving`, `_room_transition_confidence_ok` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py).

### A drive to or from the dock is no room change

A drive that starts within 60 seconds of the mission leads from the dock to the first room. Some robots
report `run` without the drive bit while they back off the dock; that is not work in a room.

A drive that ends in `hmUsrDock`, `hmMidMsn` or `hmPostMsn` leads to the dock. Once a robot is on its way
home, nothing moves the room on until it runs again, not even the `charge` when it docks.

**Seen on:** i4, #257: it was shown in the next room while it drove home; j7+: a room it could not reach
was recorded as cleaned because of the way off the dock.

**Code:** `_is_drive_off_the_dock`, `_note_way_home` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py).

### A phase between rooms counts only after half the expected time

Robots with the lewis firmware report `charge` or `hmPostMsn` for a moment between two rooms. The same
phases come with a recharge and at the end. So such a phase moves the room on only when it has just begun,
the cycle is still `clean` or `quick`, there is no error, and the robot has been in the room for at least half
of its expected time.

Half, because where a room has no time of its own, the mission's time is divided by the number of rooms,
and large rooms take longer than that.

**Code:** `_room_transition_confidence_ok` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py), `expected_room_sec` in [`mission_timer_store.py`](../../custom_components/roomba_plus/mission_timer_store.py).

### An estimate never refuses what was observed

A phase needs an estimate, since only the time tells a `charge` in a room from one between rooms. A drive
that has ended was observed, and no estimate may hold it back.

An estimate is often missing or wrong: with automatic passes the cloud gives none, and a mean over whole
missions once came to 5.9 hours for one room.

**Tried before:** half the expected time for drives as well. The room shown changed nine minutes after the
robot had. Without any estimate, it never changed.

**Seen on:** i7+, S9+.

### A robot whose drives do not match the cloud loses them

On some robots the drive bit also comes on for drives within a room, and the room shown runs ahead. Once
the cloud's timeline is there, the number of changes by drives is compared with the rooms the robot really
entered. Two missions in a row with at least two changes too many switch the drives off for this robot;
two in a row that agree switch them on again. The changes are counted while they are off, too.

A mission with one room in its timeline can only show that the drives are wrong, not that they are right.
Without an account nothing is compared.

**Seen on:** i4, #257.

**Code:** `check`, `trusted` in [`travel_rooms.py`](../../custom_components/roomba_plus/travel_rooms.py), `_travel_route_switched_off` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py).

## Which rooms were cleaned

### A room reached is not a room cleaned

The rooms before the current one count, because the robot has left them. The current one counts only if
the robot ran in it after it arrived. Without that, a robot that finds a door closed and turns back would
have cleaned the room behind it.

A room skipped by command does not count, and neither does the room the robot was in when it was sent
home.

A 900-series mission of the whole floor has no plan. Its rooms are the named ones its position was in:
the rooms asked for would be all of them.

**Tried before:** counting every room reached.

**Seen on:** j7+ with a closed door; 980: a bedroom counted as cleaned with 1 % of its floor done.

**Code:** `_observed_rooms`, `_rooms_seen_by_position`, `_leave_room_sent_home` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py).

### The last room is reported at the end of the mission

`roomba_plus_room_completed` is fired when the robot moves on. The last room has no next one, so its event
comes when the mission ends, but only when the robot ended it by itself (`hmPostMsn`), without an error, and
did not give up after it was stuck. An event cannot be taken back, so in doubt there is none.

**Code:** `_complete_the_last_room`, `_confirm_mission_end` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py).

## How long a room takes

### A room teaches its own time

What a room took is kept, from the first time on: one measurement of this room is better than the average
of whole missions divided by their rooms. Further ones go into a mean, one per room and cleaning mode,
since mopping takes another time than vacuuming. After three runs the own figure counts more than the
cloud's.

With an account the cloud's timeline teaches the times after the mission, with the real start and end of
each visit. What is measured during the mission is not used then, or the same visit would count twice.

**Tried before:** keeping only the last measurement. The same room took 197 to 250 seconds in four
missions, and the estimate jumped with it.

**Seen on:** S9+; j7+: 21 to 24 minutes for a room the cloud put at 14, #286.

**Code:** `remember`, `trusted_room_seconds` in [`room_times.py`](../../custom_components/roomba_plus/room_times.py), `_remember_measured_room_time` in
[`callbacks.py`](../../custom_components/roomba_plus/callbacks.py).

### Only a mission that ran through teaches

In a mission that was stuck, failed, was cancelled or paused, the clock ran while nothing was cleaned, and
the waiting would count into some room. Such a mission teaches nothing.

In the others a room counts when a pass in it was finished, at least a tenth of its floor was done, and it
took between 30 seconds and 3 hours. The action **Get mission** gives the reason for every room that did not
count.

**Code:** `_nothing_reason`, `_timeline_rooms` in [`room_times.py`](../../custom_components/roomba_plus/room_times.py).

### Standing still is not cleaning

A robot can get stuck in the middle of a mission, be freed and finish. iRobot calls that mission "ok" with no paused minutes, so
the rule above does not catch it. The timeline has a `pause` event with its start and end, and that time is taken off the room
it falls into. A pause without an end says nothing about its length
and is left out.

The time a robot needs to find its position again stays in.

**Seen on:** 775 Combo, #288: 131 seconds stuck made a room of 217 seconds one of 348.

**Code:** `visits`, `_paused` in [`mission_timeline.py`](../../custom_components/roomba_plus/mission_timeline.py).

### One mission can be taken out of the times

A closed door or a robot that was held up can teach nonsense without any error. A mean cannot give one run
back, so each run is logged beside it, with its mission. The action **Exclude mission from learning** takes
the runs of a mission out of the means and can put them back.

A run is taken out only where the rest still makes sense. Missions learned before there was a log are
worked out again from their records; where a mean holds fewer runs than that finds, it is left alone.

**Code:** `set_excluded`, `forget`, `seed_runs` in [`room_times.py`](../../custom_components/roomba_plus/room_times.py).

### The expected time comes from the best source there is

In this order, for each room:

1. its own time, after three runs in this cleaning mode
2. the cloud's time for one or two passes; there is none for automatic passes, since the robot decides
   during the mission
3. its own time from fewer runs, or from another mode
4. the mean of all rooms this robot was measured in

If no room has a time from any of these, the mission's time is the sum of the shortest times known for its
rooms, and last the mean of whole missions. Both are too rough to forecast an end; they only answer whether
the robot can be done with a room.

The cloud's times may arrive after the start, so a mission without any asks again.

**Seen on:** a Braava has neither passes nor drives. With the mean of whole missions it showed 99 % after one
hour of a mission of two and a half.

**Code:** `_estimates_for`, `_retry_estimates` in [`room_plan.py`](../../custom_components/roomba_plus/room_plan.py), `_compute_room_time_estimates` in [`sensor_rooms.py`](../../custom_components/roomba_plus/sensor_rooms.py).

### The cloud's time is the one for this mission's settings

The cloud has a time per room and set of settings, and two passes can take twice as long as one.

- **Classic:** the settings sent with the rooms of the command come first. Without them the robot's own count:
  `noAutoPasses` and `twoPass` at the top level of its state.
- **Prime:** the settings of each room in the command are compared with those of each estimate, and the closest
  one wins.

**Tried before:** the robot's own settings for every mission, which forecast a mission of two passes with the
times of one. On Prime, the first estimate in the list: 36 minutes where the iRobot app said 15.

**Seen on:** i7+; Prime, #280: 36 estimates per room.

**Code:** `_compute_room_time_estimates`, `_estimate_for_mission` in [`sensor_rooms.py`](../../custom_components/roomba_plus/sensor_rooms.py).

### The shortest time is for a question, not for a display

"Can the robot be done with this room?" needs the shortest time the room can take. So the shortest of all
known estimates is taken, for whatever settings, even one the cloud does not trust. A percentage or an end time
made from it would look as sure as one from a good estimate, so displays take it only on a Prime robot for
which the cloud has no times at all.

**Code:** `shortest_plausible_room_seconds`, `cached_room_seconds` in [`sensor_rooms.py`](../../custom_components/roomba_plus/sensor_rooms.py).

### The time outside the rooms is learned per robot

Leaving the dock, the drives between rooms and the way home are in no room's time. They take about the same in
every mission, so they count most in a short one. The time is what a mission took without its recharges, less
the time in its rooms by the cloud's timeline: the median of the last ten missions, at most 10 minutes, and 3
minutes until there is one.

A mission with a room skipped or not finished teaches nothing.

**Seen on:** j7+, #286: rooms of two minutes took five and six.

**Code:** `overhead_sec` in [`mission_estimate.py`](../../custom_components/roomba_plus/mission_estimate.py).

### Three clocks run during a mission

| Clock | What it counts | Used for |
|---|---|---|
| `mission_duration_min` | everything since the start | the attribute of that name |
| `effective_elapsed_min` | the same without recharging, pauses and being stuck | progress and time left |
| `run_sec` | only `run` | the time in a room |

`run_sec` adds the time from message to message. Between two `run` messages the robot ran, however quiet it
was, up to half an hour; more than that is an outage. After another phase only gaps below two minutes count.

**Tried before:** two minutes for every gap. A robot that cleans steadily has little to report, and much of
its time was lost. For the progress `run_sec` was used as well; it stood still while the robot looked for its
way.

**Code:** `on_phase_run`, `on_phase_other`, `effective_elapsed_min` in [`mission_timer_store.py`](../../custom_components/roomba_plus/mission_timer_store.py).

## Progress and the time left

What users see of it is explained in [Progress and time estimates](../explanations/estimates.md).

### Every display asks the same place for the room

The progress, the sensors for the current room and the end, the device tracker, the states of the rooms and
**Skip current room** all take the room from `_resolve_smart_tier_room_state`. A second way to find it would show
two rooms at once, or skip another room than the one shown.

**Code:** `_resolve_smart_tier_room_state`, `shown_room_index`, `mission_room_states` in [`sensor_rooms.py`](../../custom_components/roomba_plus/sensor_rooms.py).

### The clock may run ahead of the room, but not behind it

Without a position, the time run and the times of the rooms say which room it is. That can be ahead of the
room tracking. It is never behind: a room the robot was seen to leave is not shown again. When the clock has
run past all estimates, the tracking says which room it is and how long the rest takes.

**Tried before:** only the clock. A mission that took longer than its estimates showed 0 minutes left, with
one of four rooms not started.

**Seen on:** i7+.

**Code:** `_resolve_smart_tier_room_state` in [`sensor_rooms.py`](../../custom_components/roomba_plus/sensor_rooms.py).

### The percentage takes the further of time and rooms

With a plan there are two figures: the time run against the time of all rooms and the time outside them, and
the rooms done against the rooms planned, with the part of the current one. The higher one is shown. Rooms
count only once the robot was seen to change rooms.

A run without a plan has only the time, against the whole home.

It ends at 99, since only the robot knows when it is done, and it never goes down within a mission.

**Tried before:** only the time. A room cleaned faster than expected did not count, and the percentage stayed
at 0 while the next room was shown.

**Seen on:** i7+.

**Code:** `native_value` of `RoombaMissionProgress`, `whole_home_estimate_sec` in [`sensor_rooms.py`](../../custom_components/roomba_plus/sensor_rooms.py).

### The progress uses the robot's own start time

`mssnStrtTm` is the time the robot started the mission, so nothing is lost while it is quiet. Recharging,
pauses and being stuck are taken off, as in `effective_elapsed_min`, which is used where there is no start time.
A start in the future or more than a day ago is ignored.

**Seen on:** i7+: its own counter `mssnM` stayed 0; j7, #337: from 2 % to 99 % after a pause of 90 minutes,
before pauses were taken off.

**Code:** `_mission_elapsed_wall_sec` in [`sensor_rooms.py`](../../custom_components/roomba_plus/sensor_rooms.py).

### A finished mission shows 100 percent

When the robot drives home or charges after its work, the value becomes 100, since estimates can be far off: a
mission of four minutes had reached 34 %. The value stays until the next mission starts. A mission that was
stopped keeps what it had reached.

`charge` with the cycle still running is a recharge: the value waits.

The phase alone does not say whether a mission runs. Robots with the lewis firmware send only changes, so the
last phase can be old; as long as a mission is stored and the phase is none of those that end it, the value
goes on.

**Seen on:** j7+, #286: 100 % during a recharge.

**Code:** `native_value` of `RoombaMissionProgress` in [`sensor_rooms.py`](../../custom_components/roomba_plus/sensor_rooms.py).

## On a Prime robot

**Applies to:** Prime robots.

### The timeline says where the robot is

Its newest entry counts, if it says a place: a room, a drive to a room, or the end of the mission. Three others look like
a change of room and are none:

| Entry | Why the room stays |
|---|---|
| `traversal`, a region crossed on the way | the robot does not clean there |
| a drive to the dock with reason 11 | it washes its pads and comes back |
| an entry that began before the one shown | the last room is sent once more before it is closed |

In a mission with a plan, a drive to a planned room shows it already. In one without, a room is added when the robot is
in it, because a drive can still end elsewhere. The clock never moves the display. A region without a name is left out, unless it
is in the plan.

**Seen on:** #280: on the way to its first room a robot crossed two others, and the second room was shown after 50 seconds.
Roomba Mini: still in the hall while the display was in the bedroom.

**Code:** `_follow_robot`, `_event_places_robot`, `_show_room` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py).

### A room finished is not a room left

`roomba_plus_room_completed` needs both: the robot says the room is done, and it is somewhere else. Rooms that were stopped
or skipped are left as well, and one with two passes can be done twice.

**Code:** `FinishedRooms` in [`prime_finished_rooms.py`](../../custom_components/roomba_plus/prime_finished_rooms.py).

### The plan comes from the command that started the mission

A mission from the app, a schedule or Home Assistant has its rooms in the robot's last command. The command counts if
it is a start and lies within ten minutes of the mission's, because its time comes from another clock. Without such a command the plan is empty, and
the timeline fills it.

The plan of the mission before always goes. Only one that Home Assistant has just written for this start stays, while its
command has not come back yet.

Zones have their names only in the command. The map has none for them.

**Seen on:** #259: three rooms from the app had no plan, and a room of an old mission was shown for hours. One account:
eight zones, all without a name in the map.

**Code:** `_plan_new_mission`, `_regions_of_start`, `prime_region_names_from_command` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py).

---

[Development](README.md) · [Missions](missions.md) · [Room commands](room-commands.md) · [Documentation home](../README.md)
