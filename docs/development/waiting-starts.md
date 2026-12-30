[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Starts that wait

# Starts that wait

When a robot can take its next mission, how much battery it needs for it, and how Roomba+ knows the battery level
between two reports.

**Applies to:** Classic and Prime robots; each section says which one it is about.

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| know why a docked robot is not ready yet | [Ready for the next mission](#ready-for-the-next-mission) |
| know how much battery a start waits for | [How much battery a start needs](#how-much-battery-a-start-needs) |
| know why Roomba+ works with another level than the battery sensor shows | [The level between two reports](#the-level-between-two-reports) |

How to use this is in [Scripts and Assist](../guides/scripts-and-assist.md#start-a-room-only-once-the-battery-covers-it).

## How it works

A script sends a robot from room to room, with `min_battery` on each start. A start goes out when three
things hold:

```mermaid
flowchart LR
    A["A start with<br/>min_battery"] --> B{"No mission open?"}
    B -- yes --> C{"Battery high<br/>enough?"}
    C -- yes --> D{"Robot ready?"}
    D -- yes --> E["Start"]
    B -- no --> W["Wait"]
    C -- no --> W
    D -- no --> W
```

Roomba+ looks every 30 seconds, and at once when the robot becomes ready.

| Step | Where |
|---|---|
| Tell when the robot is ready | [`mission_handoff.py`](../../custom_components/roomba_plus/mission_handoff.py) |
| Work out the battery needed, wait, start | [`battery_wait.py`](../../custom_components/roomba_plus/battery_wait.py) |
| Know the level now | [`battery_estimate.py`](../../custom_components/roomba_plus/battery_estimate.py) |
| Note what a mission used | [`mission_battery.py`](../../custom_components/roomba_plus/mission_battery.py) |

### After a mission, message by message

A j7 comes home, from [`classic_j7_clean_base_rooms_one_by_one_rc3.json`](../../tests/fixtures/recordings/classic_j7_clean_base_rooms_one_by_one_rc3.json).
`t` is in seconds.

| `t` | The robot sends | What Roomba+ makes of it |
|---|---|---|
| 10774 | `charge`, cycle `none`, `notReady` 0 | the mission is over; the robot looks ready, but its map work is still to come |
| 10785 | `notReady` 39 | it saves its map |
| 10811 | `notReady` 68 | it loads its map again |
| 10819 | `notReady` 0 | done; now 15 quiet seconds |
| 10834 | nothing | ready |

## Before you change something

| To change … | Function | Tests |
|---|---|---|
| when a robot is ready | `ReadyForMission` in [`mission_handoff.py`](../../custom_components/roomba_plus/mission_handoff.py) | `TestAfterAMission`, `TestTheRule` in [`test_mission_handoff.py`](../../tests/test_mission_handoff.py) |
| what `auto` waits for | `needed_battery`, `room_use` in [`battery_wait.py`](../../custom_components/roomba_plus/battery_wait.py) | `TestWhatARoomNeeds` in [`test_battery_wait.py`](../../tests/test_battery_wait.py) |
| when a waiting start goes or gives up | `BatteryWait` in [`battery_wait.py`](../../custom_components/roomba_plus/battery_wait.py) | `TestTheStartWaits`, `TestTheWaitingStartIsShown` in [`test_battery_wait.py`](../../tests/test_battery_wait.py) |
| the level between reports | `BatteryClock` in [`battery_estimate.py`](../../custom_components/roomba_plus/battery_estimate.py) | `TestCarriedForward`, `TestOnlyOnAClock`, `TestTheChargingRate` in [`test_battery_estimate.py`](../../tests/test_battery_estimate.py) |
| the battery a mission used | `note_resume`, `finish` in [`mission_battery.py`](../../custom_components/roomba_plus/mission_battery.py) | `TestStartAndEnd` in [`test_mission_battery.py`](../../tests/test_mission_battery.py) |

## Ready for the next mission

**Applies to:** Classic robots.

### Docked is not ready

After a mission a Smart Map robot saves its map (`notReady` 39) and loads it again (68). Before, between and
after the two it reports 0 for a moment. A start in that time is accepted and dropped: the robot goes back to
charging, and the room looks done.

So after a mission it is ready when the map was loaded again and `notReady` has been 0 for 15 seconds. An i7
loads its map twice, 14 seconds apart. If no map work shows within 5 minutes, there is none to wait for.

Only a mission that cleaned (`run`) has map work after it; emptying the bin has none. A robot without a Smart
Map only needs the 15 seconds.

**Seen on:** i7, i8, j7, j9 and Braava jet m6. The map work ends between 26 and 134 seconds after the mission.

**Code:** `ReadyForMission` in [`mission_handoff.py`](../../custom_components/roomba_plus/mission_handoff.py).

### A mission that opens right after the request was started before it

A script may send `clean_room` for one room and at once for the next, with `min_battery`. The first call returns
before the robot reports its mission. So a mission that opens within 90 seconds of the request is waited out.
One that opens later was started some other way, and the waiting start gives up.

**Code:** `STARTED_JUST_BEFORE` in [`battery_wait.py`](../../custom_components/roomba_plus/battery_wait.py).

## How much battery a start needs

**Applies to:** Classic and Prime robots.

### The rooms' own use comes first

`auto` takes what each room used in its last five missions of that room alone, as a median. A room without
such a mission counts with its estimated time and the robot's use per minute. Then 15 % are added to the sum,
and 15 points as a reserve, and the result is kept between 30 and 95.

The whole home takes the same from its last five runs. If the missions so far do not say, the start is refused.

The reserve is 15 points because that is where robots turn back: at 13 to 18 % in the recordings. A robot that
would end a room below that recharges in the middle of it.

**Tried before:** 8 points. A j7+ recharged in the middle of a room it had started with a full enough battery.

**Seen on:** i7 13 %, i8 13 to 15, j7+ 16, Combo Essential 18; #286.

**Code:** `needed_battery` in [`battery_wait.py`](../../custom_components/roomba_plus/battery_wait.py).

### A mission with a recharge is added up in parts

The use is the level at the start less the level at the end. A robot that went home at 15 %, charged to 80 and
ended at 60 used more than that says. So its use is added up: from the start to the dock, and from leaving the
dock to the end.

This needs the levels at the dock, which Roomba+ knows only with the [level between two reports](#the-level-between-two-reports).
Without them, and on Prime, `battery_used_pct` is unknown and `battery_recharged` true.

**Tried before:** leaving out every mission with a recharge. `auto` never learned the rooms that need one, which are
the ones it is for.

**Code:** `note_dock`, `note_resume`, `finish` in [`mission_battery.py`](../../custom_components/roomba_plus/mission_battery.py).

## The level between two reports

**Applies to:** Classic robots that report on a clock: i, j, Braava jet m6.

### The level is carried forward

These robots send `batPct` about every 12 minutes, whether it changed or not. In between it is out of date: a
room started on a reported 42 % when the battery was at 33.

So the last report is carried forward: down by the robot's own use per minute while it cleans or drives, up by
its charging rate on the dock. As long as no rate was measured, nothing is added, so a start never comes too
early. After 30 minutes without a report the last one counts as it is.

The battery sensor shows what the robot reported. Only waiting starts and the use of a mission take the
carried level.

**Seen on:** i7, i8, j7, j9, m6: 11 to 15 minutes between reports.

**Code:** `BatteryClock` in [`battery_estimate.py`](../../custom_components/roomba_plus/battery_estimate.py).

### Only a robot on a clock is carried forward

A Combo Essential reports every point as it changes, a 600-series in steps of ten at no fixed time. There, no
report means something else. So a robot counts as on a clock when two intervals in a row were 10 to 15
minutes long, and until two in a row are shorter than that.

This is kept over a restart, or the first rooms of a day would go by old reports. A report of the same level
sooner than 10 minutes is the state sent again after a reconnect and not counted.

**Code:** `BatteryClock.regular`, `learned`, `restore` in [`battery_estimate.py`](../../custom_components/roomba_plus/battery_estimate.py).

### The charging rate comes from below 90 percent

Robots charge at one rate up to about 90 % and slow down above it. So only intervals that end by 90 % teach the
rate, it is the median of the last five, and it carries the level no further than 90.

**Tried before:** the newest interval. After each full charge it was too low, and the next start waited too long.

**Seen on:** i8: 0.96 to 1.02 points a minute from 15 to 79 %; Braava jet m6: 0.75 up to 90, then 0.24 and 0.04 at
the end.

**Code:** `BatteryClock.note` in [`battery_estimate.py`](../../custom_components/roomba_plus/battery_estimate.py).

---

[Development](README.md) · [Missions](missions.md) · [Rooms](rooms.md) · [Documentation home](../README.md)
