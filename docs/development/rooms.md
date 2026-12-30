[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Rooms

# Rooms during a mission

How Roomba+ knows which room the robot is in, when a room is done, and how long it takes.

**Applies to:** Classic robots, unless a rule says otherwise. A Prime robot names its room itself, in the
timeline it sends while it cleans (`_show_room` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py)).

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| see what a robot really sends | [One mission, room by room](#one-mission-room-by-room) |
| know why the wrong room is shown | [The next room](#the-next-room) |
| know why a room is or is not recorded as cleaned | [Which rooms were cleaned](#which-rooms-were-cleaned) |
| know where the time of a room comes from | [How long a room takes](#how-long-a-room-takes) |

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
| when a phase moves the room on | `_room_transition_confidence_ok` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py) | `TestTheRoomFloorAgainstARealMission` in [`test_callbacks.py`](../../tests/test_callbacks.py) | |
| how a position becomes a room | `PositionRoomTracker` in [`position_room.py`](../../custom_components/roomba_plus/position_room.py) | `TestRoomFromThePosition` in [`test_callbacks.py`](../../tests/test_callbacks.py), [`test_position_room.py`](../../tests/test_position_room.py) | |
| when drives are ignored | `check` in [`travel_rooms.py`](../../custom_components/roomba_plus/travel_rooms.py) | `TestDrivesInsideARoomOnARobotWhoseTravelSignalDoesNotMatch` in [`test_callbacks.py`](../../tests/test_callbacks.py), [`test_travel_rooms.py`](../../tests/test_travel_rooms.py) | |
| which rooms are recorded as cleaned | `_observed_rooms` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py) | `TestAReachedRoomIsNotACleanedRoom`, `TestRoomsThatAreGuesses` in [`test_callbacks.py`](../../tests/test_callbacks.py) | [j7, a room it could not reach](../../tests/fixtures/recordings/classic_j7_clean_base_rooms_path_blocked_recharge_b4.json) |
| the event for the last room | `_complete_the_last_room` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py) | `TestTheLastRoomCompletes` in [`test_callbacks.py`](../../tests/test_callbacks.py) | [j7, rooms one by one](../../tests/fixtures/recordings/classic_j7_clean_base_rooms_one_by_one_rc3.json) |
| what a room teaches | `_remember_measured_room_time` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py), `remember` in [`room_times.py`](../../custom_components/roomba_plus/room_times.py) | `TestMeasuredRoomTimesAverage` in [`test_callbacks.py`](../../tests/test_callbacks.py), [`test_room_times.py`](../../tests/test_room_times.py) | |

Then run [`tests/test_recorded_missions.py`](../../tests/test_recorded_missions.py) and [`tests/test_entity_values.py`](../../tests/test_entity_values.py):
they play the recordings through the real integration. The second shows each entity value your change
moves.

## The next room

### The position decides where there is one

A position that lies in a room says where the robot is. Drives and phases only say that something
changed, and the plan guesses to what. So while positions arrive that lie in a room, only they move the
room, in whatever order the robot takes.

A room counts after 15 seconds in it with at least 3 positions: driving through a hall does not change the
room. A position outside every room changes nothing. After 60 seconds without a position in a room, drives
and phases decide again.

**Code:** `PositionRoomTracker` in [`position_room.py`](../../custom_components/roomba_plus/position_room.py), `_apply_position_room` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py).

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

---

[Development](README.md) · [Missions](missions.md) · [Documentation home](../README.md)
