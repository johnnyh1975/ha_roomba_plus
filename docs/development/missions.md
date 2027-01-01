[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Missions

# Missions

When a mission starts and ends, how its result is found, what is stored, and what the cloud adds later.

**Applies to:** Classic and Prime robots. A Classic robot tells Home Assistant about its mission while
it runs; Roomba+ decides from its messages. A Prime robot keeps the history itself; Roomba+ reads it.
Each section says which one it is about.

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| see what a robot really sends | [One mission, message by message](#one-mission-message-by-message) |
| know why a mission did not start or end when you expected | [Start and end](#start-and-end) |
| know why a mission has this result | [The result](#the-result) |
| know what the robot does now | [What the robot does now](#what-the-robot-does-now) |
| know what a stored mission says, and what its gaps mean | [What is stored](#what-is-stored) |
| know what changes minutes after the mission | [What the cloud adds](#what-the-cloud-adds) |
| know how a Prime mission gets here | [Prime](#prime) |

What the fields of a cloud mission mean is in roombapy-prime,
[missions.md](https://github.com/johnnyh1975/roombapy-prime/blob/main/docs/protocol/missions.md).

## How it works

A Classic robot reports `cleanMissionStatus` with a `phase` (what it does now) and a `cycle` (whether a
mission is open). A mission with a recharge looks like this, as phase/cycle:

```mermaid
stateDiagram-v2
    direction LR
    [*] --> run: started
    run --> hmMidMsn: battery low or bin full
    hmMidMsn --> charge: recharges, cycle still clean
    charge --> run: goes on
    run --> hmPostMsn: done, drives home
    hmPostMsn --> evac: empties its bin
    evac --> docked
    hmPostMsn --> docked
    state "charge, cycle none" as docked
    docked --> [*]: over
```

| Step | Where |
|---|---|
| Read the messages, decide start and end | [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py) |
| Keep the running mission, announce start and end | [`mission_flow.py`](../../custom_components/roomba_plus/mission_flow.py) |
| Work out the result, make the record, fire `roomba_plus_mission_completed` | [`mission_end.py`](../../custom_components/roomba_plus/mission_end.py) |
| Store it, once | [`mission_store.py`](../../custom_components/roomba_plus/mission_store.py) |
| Ask the cloud for its report, take in what it says | [`cloud_catch_up.py`](../../custom_components/roomba_plus/cloud_catch_up.py), [`cloud_refresh.py`](../../custom_components/roomba_plus/cloud_refresh.py) |
| Read the history of a Prime robot | [`prime_mission_sync.py`](../../custom_components/roomba_plus/prime_mission_sync.py) |

Which room the robot is in during a mission is on its own page, [Rooms](rooms.md).

### One mission, message by message

A j7 cleans one room, recharges on the way and empties its bin, from
[`classic_j7_clean_base_recharge_evac.json`](../../tests/fixtures/recordings/classic_j7_clean_base_recharge_evac.json). `t` is in
seconds; the recording begins during the mission.

| `t` | The robot sends | What Roomba+ makes of it |
|---|---|---|
| 0 | `run`, cycle `clean`, `nMssn` 583, counters still at 582 | the mission is open |
| 182 | `hmMidMsn` | on its way to recharge or to empty its bin |
| 255 | `evac`, cycle still `clean` | still the same mission |
| 279 | `charge`, cycle still `clean` | not the end: the cycle is open |
| 282 | `rechrgTm` set, `rechrgM` still 0 | it recharges; Roomba+ measures the time itself |
| 2844 | `run` | the recharge is over: 43 minutes |
| 3516 | `hmPostMsn` | the robot is done and drives home |
| 3560 | `evac`, then `charge`, cycle still `clean` | not the end yet |
| 3581.7 | `charge`, cycle `none` | looks like the end; 2 messages and 2 seconds are needed |
| 3581.8 | `bbmssn`: `nMssnOk` 457 → 458, `nMssn` 583 | the robot counts it as done |

The record: `completed`, `recharge_min` 43.

## Before you change something

| To change … | Function | Tests | A recording that shows it |
|---|---|---|---|
| when a mission starts | `_handle_mission_start` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py) | `TestADockedEvacuationIsNotAMission` in [`test_callbacks.py`](../../tests/test_callbacks.py) | [j7, by schedule](../../tests/fixtures/recordings/classic_j7_clean_base_scheduled.json) |
| when a mission ends | `_read_end_signal` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py) | `TestRoomIndexCorroboration`, `TestEndGateInvariant` in [`test_callbacks.py`](../../tests/test_callbacks.py) | [j7, rooms one by one](../../tests/fixtures/recordings/classic_j7_clean_base_rooms_one_by_one_rc3.json) |
| what a restart does | `_resume_kept_mission` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py) | `TestAMissionKeptForARestart` in [`test_mission_flow.py`](../../tests/test_mission_flow.py), `TestHomeAssistantAwayAsTheMissionEnds` in [`test_recorded_missions.py`](../../tests/test_recorded_missions.py) | [600 series](../../tests/fixtures/recordings/classic_600_app_no_position.json) |
| the result | `_confirm_mission_end` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py), `_result_of` in [`mission_end.py`](../../custom_components/roomba_plus/mission_end.py) | `TestHowAMissionEnds` in [`test_callbacks.py`](../../tests/test_callbacks.py), `TestRecordMissionOutcomes` in [`test_mission_end.py`](../../tests/test_mission_end.py) | [j7, gave up](../../tests/fixtures/recordings/classic_j7_clean_base_rooms_path_blocked_recharge_b4.json), [Braava, carried on](../../tests/fixtures/recordings/classic_braava_m6_rooms_lid_opened_b4.json) |
| the recharge time | `_note_recharge_on_dock` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py) | `TestARechargeIsTimedInCharge` in [`test_callbacks.py`](../../tests/test_callbacks.py) | [j7, one recharge](../../tests/fixtures/recordings/classic_j7_clean_base_recharge_evac.json) |
| what makes two records one | `async_append` in [`mission_store.py`](../../custom_components/roomba_plus/mission_store.py) | `TestAsyncAppend`, `TestDuplicateGuard` in [`test_mission_store.py`](../../tests/test_mission_store.py) | |
| what the cloud may correct | `_merge_cloud_fields` in [`mission_store.py`](../../custom_components/roomba_plus/mission_store.py) | `TestMergeCloudFieldsB1Ext`, `TestError224Correction` in [`test_mission_store.py`](../../tests/test_mission_store.py) | |
| the type of the event for a mission's end | `mission_outcome` in [`mission_result.py`](../../custom_components/roomba_plus/mission_result.py) | `TestTheType`, `TestRoomsNotReached` in [`test_mission_result.py`](../../tests/test_mission_result.py) | |
| which command a mission belongs to | `mission_command`, `mission_command_regions` in [`mission_rules.py`](../../custom_components/roomba_plus/mission_rules.py) | `TestMissionCommandRegions`, `TestAPauseResumeOrSkipKeepsTheMissionsRooms` in [`test_mission_rules.py`](../../tests/test_mission_rules.py) | |
| what the archive takes in | `async_delta_update`, `_async_page_back` in [`mission_archive.py`](../../custom_components/roomba_plus/mission_archive.py) | `TestMissionArchiveAppend`, `TestInitialLoad` in [`test_mission_archive.py`](../../tests/test_mission_archive.py) | |
| when the cloud is asked | `CloudCatchUp` in [`cloud_catch_up.py`](../../custom_components/roomba_plus/cloud_catch_up.py) | `TestMissionCompleteCallback` in [`test_cloud_catch_up.py`](../../tests/test_cloud_catch_up.py) | |
| a Prime mission | `prime_entry_to_record` in [`prime_mission_sync.py`](../../custom_components/roomba_plus/prime_mission_sync.py) | `TestFieldMapping`, `TestResultMapping` in [`test_prime_mission_sync.py`](../../tests/test_prime_mission_sync.py) | [Roomba Mini, whole home](../../tests/fixtures/recordings/prime_mini_ha_whole_home_evac.json) |

Then run [`tests/test_recorded_missions.py`](../../tests/test_recorded_missions.py) and [`tests/test_entity_values.py`](../../tests/test_entity_values.py):
they play the recordings through the real integration. The second shows each entity value your change
moves.

## Start and end

**Applies to:** Classic robots.

### A start needs a cleaning phase and a cycle that is not evac

A mission starts with the first message in `run`, `hmMidMsn` or `evac`, unless the cycle is `evac`.

A robot on its dock that is told to dock empties its bin. Its phase then switches between `charge` and
`run`, with the start time of its last mission, days ago. Only the cycle tells the two apart. The rule
excludes `evac` rather than asking for `clean`: a message without a cycle says nothing against a
mission.

**Seen on:** i3, firmware daredevil 2.6.0.

**Code:** `_handle_mission_start` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py).

### What the end needs is noted at the start

The start time, the rooms asked for and the counters (`nStuck`, `nPicks`) are kept when the mission
starts.

A 900-series robot sets `mssnStrtTm` to 0 in its last message, `lastCommand` may hold a later command by
then, and the counters are lifetime counters: only their difference is about this mission.

**Code:** `MissionState` in [`mission_flow.py`](../../custom_components/roomba_plus/mission_flow.py).

### The last command may not be the mission's

`lastCommand` is the last command the robot got, not the one that started its mission. Two cases:

- **A start with the button on the robot** names no rooms, and `lastCommand` still holds the command before it.
  The mission's `initiator` tells: with `manual` and `dockBtn`, no rooms are read from the command.
- **`pause`, `resume` and `skip`** are commands as well and name no rooms. The command before them is kept, and
  the mission's rooms are read from that one.

**Seen on:** a mission of 44 minutes from the button was stored as the zone cleaned before; S9+: no planned
rooms after a skip.

**Code:** `mission_command`, `mission_command_regions` in [`mission_rules.py`](../../custom_components/roomba_plus/mission_rules.py), `hold_command` in
[`mission_request.py`](../../custom_components/roomba_plus/mission_request.py).

### A pause between rooms is not the end

`stop`, `completed` and `cancelled` end a mission at once. `charge` and `hmPostMsn` end it only when all
of this holds:

1. The cycle is neither `clean` nor `quick`.
2. Two messages in a row say so, for at least 2 seconds.
3. No planned room is left, or the signal has held for 90 seconds.

Some robots report `charge` or `hmPostMsn` for a moment between two rooms. Each condition covers what
the one before misses: the cycle was wrong in a single message, then in two messages 21 ms apart, and
once for 12 seconds. The 90 seconds are there because the count of rooms can be wrong as well: the
robot may be done while Roomba+ still waits for a room. Condition 3 is left out when nothing could have
moved the room on (no time estimate for any room), when the robot's position tells the room, and when
the user sent the robot home. It is met early when the cloud already
lists every planned room as closed.

**Tried before:** `nMssn` does not help, it changes only with the next mission. A longer wait instead of
condition 3 fits one robot and not the next. Condition 3 without a limit left missions open for good.

**Seen on:** i7+, firmware lewis 22.52.10. `charge` with an open cycle between rooms:
[`classic_j7_clean_base_rooms_one_by_one_rc3.json`](../../tests/fixtures/recordings/classic_j7_clean_base_rooms_one_by_one_rc3.json).

**Code:** `_read_end_signal`, `_has_unvisited_planned_rooms` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py); the numbers in
[`const.py`](../../custom_components/roomba_plus/const.py).

### The end is checked every 30 seconds as well

A robot on its dock sends its battery level, but `cleanMissionStatus` only when it changes. Without a
message there is nothing to count the seconds of the rule above, and the mission would stay open until
the next one. So the last known state is read again every 30 seconds while a mission is open.

This runs on the event loop (`@callback`): it uses the same state as the messages do.

**Seen on:** i7+; 29 seconds without a message right after docking.

**Code:** `_async_recheck_stuck_end_state` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py).

### The same start time within two minutes is not a new mission

After the end a robot may repeat an older state, with the start time of the mission that is over. If a
mission with that start time ended less than 2 minutes ago, it does not start again. An older one does:
a 900-series robot keeps its start time across recharges, and what follows is a part of its own.

**Code:** `_mission_already_terminal` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py).

### A restart of Home Assistant does not end a mission

What the record needs is saved when it changes, and otherwise about every 5 minutes. After the restart:

| The robot reports | Roomba+ |
|---|---|
| the same mission, still running | goes on with it, without a second `mission_started` |
| no mission, Home Assistant was away for 10 minutes or less | ends it as usual |
| no mission, away for longer | ends it at the last time it was seen running, without `mission_completed` |

An automation must not act on a mission that ended hours ago. How long Home Assistant was away is
measured when it starts, not at the robot's first message: a robot on its dock can be silent for hours.
A mission saved more than a day ago is dropped.

The mission is recognised by its start time, as it began or as the robot last reported it: a Combo
Essential moves it 14 seconds into the mission. A 600-series clears it at the end; then the mission number
tells. Times are saved as wall-clock time, since the monotonic clock starts again with the computer.

**Code:** `_resume_kept_mission` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py), `MissionFlow.keep` and `resumable` in
[`mission_flow.py`](../../custom_components/roomba_plus/mission_flow.py).

## The result

**Applies to:** Classic robots, unless a rule says otherwise.

The first line that fits decides:

| What happened | `result` |
|---|---|
| the start was blocked for too long | `blocked_timeout` |
| it ran out of battery on the way (error 46) and `nStuck` rose during the mission | `error` |
| it got stuck and [carried on](#stuck-carried-on-or-gave-up) | `stuck_and_resumed` |
| it got stuck and gave up | `stuck_and_abandoned` |
| it drove home to recharge and ended there, without an error | `cancelled`, with `ended_by: low_battery` |
| nothing went wrong, but [the robot does not count it as done](#the-robots-own-count-decides-a-quiet-stop) | `cancelled` |
| an error [at any time in the mission](#an-error-counts-for-the-whole-mission) | `error` |
| the phase is `cancelled` | `cancelled` |
| `nStuck` rose, but this was not noticed while the mission ran | `stuck` |
| none of these | `completed` |

### An error counts for the whole mission

The last error of the mission counts, not only one in its last message. An error can clear itself on the
way: a robot that failed with error 42 docked without one, and the mission read as completed.

**Code:** `_note_trouble` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py).

### An empty battery is not being stuck

A robot that gives up with error 46 (low battery) also raises `nStuck`. Error 46 therefore decides
before the counter does.

**Seen on:** i3; at 6 % battery it gave up 13 seconds after it was sent home.

**Code:** `_confirm_mission_end` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py).

### Stuck: carried on or gave up

The first answer that is known decides:

1. The robot does not count the mission as done ([its own counters](#the-robots-own-count-decides-a-quiet-stop)): it
   gave up.
2. It drove home by itself (`hmPostMsn`) after it was stuck: it carried on.
3. The cloud's timeline shows, after the time it got stuck, a finished pass or a drive to the dock: it
   carried on.
4. More than 5 minutes passed between its return to work and the end: it carried on.

At the end of a mission the timeline is almost never there. The time it got stuck is kept on the record
(`stuck_at_ts`), and the timeline can still turn `stuck_and_abandoned` into `stuck_and_resumed` later.

The count comes first because a robot can drive home by itself without having done its work: it found the
way to a room blocked twice and counted both missions as failed.

**Tried before:** answer 4 alone. The time starts again with every return to work, so a mission of 168
minutes with a short last room read as given up. It is the last resort only.

**Seen on:** j7+ (blocked twice), Braava jet m6 (freed by hand, cleaned on for 20 minutes), #286.

**Code:** `_confirm_mission_end` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py), `recovered_after_stuck` in [`mission_timeline.py`](../../custom_components/roomba_plus/mission_timeline.py).

### The robot's own count decides a quiet stop

A robot that is stopped where it stands, or left paused until it gives up, ends without an error. Its
counters in `bbmssn` tell: with each mission exactly one of `nMssnOk` (done), `nMssnC` (cancelled) and
`nMssnF` (failed) goes up. If that is not `nMssnOk`, the mission is `cancelled`.

The counters come in a message after the end, so a mission that would count as completed waits up to 5
seconds for them. They are used only when `nMssn` says that they are this mission's. A mission that ended
with a drive home (`hmPostMsn`) does not wait.

| Robot | The counters come |
|---|---|
| i7, i8, j7, j9 and Braava jet m6 | 0.1 to 0.3 s after the end, in every recording |
| 600 series | minutes later, too late to be used (273 s in [`classic_600_app_no_position.json`](../../tests/fixtures/recordings/classic_600_app_no_position.json)) |
| Combo Essential | without `nMssnOk`, so they cannot be used |

The record says `result_from_counters`, because the count tells that the mission was not finished, not
why. The cloud's result replaces such a `cancelled`.

**Seen on:** j7, paused after 10 seconds and given up after 90 minutes, #339.

**Code:** [`mission_counters.py`](../../custom_components/roomba_plus/mission_counters.py).

### A room is only called missed when the rooms were observed

`roomba_plus_mission_result` says `completed_with_skips` when rooms were left out. A room skipped by command is
known. A room not reached is only claimed when the cleaned rooms were observed: with `rooms_source`
`requested` or `awaiting_cloud`, nobody knows, and every room would be listed.

An empty list of cleaned rooms counts only when it comes from the robot's own room events: then the mission was
stopped in its first room and left all of them out.

**Code:** `mission_outcome`, `_cleaned_rooms`, `rooms_left_out` in [`mission_result.py`](../../custom_components/roomba_plus/mission_result.py).

### A short run that did nothing is not a mission

A run without area, without having been stuck and without `nPicks` rising is not stored when it took less
than 30 seconds, or when its start is unknown.

A 980 reports such runs of its own accord, and iRobot's history has none of them. A run with an unknown
start is stored if it cleaned something: a real mission ends with its area.

**Seen on:** two 980; eleven of the sixteen missions stored for one of them were such runs.

**Code:** `async_record_mission` in [`mission_end.py`](../../custom_components/roomba_plus/mission_end.py).

## What the robot does now

**Applies to:** all robots.

### What runs now is a MissionStatus

A Classic robot sends `cleanMissionStatus` in its messages, a Prime robot in the shadow `ro-currentstate`, with the
same names. Both become a `MissionStatus`, and whoever wants to know what the robot does reads its attributes. Only
`mission_status.py` knows the robot's names, and `scripts/check_package_rules.py` refuses them elsewhere.

| You have … | Read |
|---|---|
| a state or a message | `MissionStatus.of(state)` |
| the runtime data, of either kind of robot | `MissionStatus.now(data)` |
| a message that may lack the mission, where an empty value would stay wrong | `MissionStatus.merged(entry, message)` |
| a message, and only want to know whether it is about the mission | `tells_mission(message)` |

What the robot has not said is None, or empty for `phase` and `cycle`. That is not the same as 0 or `none`: an error
is over when the cycle is `none`, not when it is unknown.

**Tried before:** reading the dictionary in each place. Forty modules did, in several ways to ask whether a mission is
open, and a misspelt key looked like a robot that had said nothing.

### A command is a RobotCommand

A command has the same shape wherever it is: in `lastCommand` of a Classic robot, in the shadow `rw-software` of a
Prime robot, in a schedule and in a stored mission. All of them become a `RobotCommand` with a tuple of `Region`, and
how to clean is a `CleanSettings`, on the command and on each region. Only `robot_command.py` knows the robot's names;
`scripts/check_package_rules.py` refuses `lastCommand` elsewhere.

| You have … | Read |
|---|---|
| a state or a message | `RobotCommand.of(state)` |
| the runtime data, of either kind of robot | `RobotCommand.last(data)` |
| a message that may lack the command, where an empty value would stay wrong | `RobotCommand.merged(entry, message)` |
| a command of a schedule, a favorite or a record | `RobotCommand.read(command)` |
| a state, and want every room or the map it names | `region_ids_in(state)`, `map_in_use(state)` |

Which command belongs to the running mission is another question:
[The last command may not be the mission's](#the-last-command-may-not-be-the-missions). A region is named by
`region_id` in the recordings; `rid` and `id` are read as well, and `Region.id` is any of them. `sent` holds the
object as it came, to send it again or to compare it as a whole, not to read single values from it.

**Code:** `MissionStatus` in [`mission_status.py`](../../custom_components/roomba_plus/mission_status.py).

## What is stored

**Applies to:** all robots.

### Every mission is a MissionRecord

A mission comes from the end of a Classic mission, from iRobot's history (Classic), from the Prime
history, or from the stored file and an import. Each makes a `MissionRecord` (`mission_record.py`), and
whoever reads a mission reads its attributes. The stored file, the REST answers and the export keep the
keys they always had, so that an older version can read the file. Only `mission_record.py` knows those
keys.

The names iRobot's cloud uses are read in one place, for Classic in `mission_from_history()`
(`mission_archive.py`). A value that does not fit, such as a key from a later version, is kept and written
back as it came, but not read. An entry without an id is left out, with a warning in the log.

### The archive holds the cloud's missions with their timeline

The mission store holds the missions of the last months for the sensors, 365 at most. The archive
(`mission_archive.py` for Classic) keeps what the cloud says of up to 800, with the timeline as it came.
A new reader takes what it needs from there and finds the old missions too, and a mistake in reading can
be put right later. Beside the timeline only `rooms_completed` and `room_visits` are stored.

### The archive is filled from the newest mission back

First comes the recent window, which every refresh of the cloud brings as well. Then the older missions, page
by page from the oldest one stored, with `maxReports` and `exclusiveStartTimestamp`. It ends for good when the
cloud has nothing older, the archive is full, the cloud refuses the request, or the
[counter was reset](#a-lower-mission-number-can-mean-a-reset). After any other failure the next start goes on
where it stopped.

A page has 100 missions. If the cloud refuses that, 10 are tried, the size that was measured.

**Tried before:** `count` and `before`. The robots' cloud ignores them and sends the recent window each time.

**Seen on:** 980, i7.

**Code:** `async_initial_load`, `_async_page_back` in [`mission_archive.py`](../../custom_components/roomba_plus/mission_archive.py).

### A lower mission number can mean a reset

`nMssn` starts again after a factory reset or with a replacement robot, and its numbers are then all stored
already. A low number alone does not say so, since each refresh brings older missions again. It is a reset when
a stored number below the highest one comes with a later start than the highest one has.

The other way round, reading back in time, numbers must fall. An older mission with a higher number is from
before a reset, and reading stops there.

**Code:** `_take`, `_async_page_back` in [`mission_archive.py`](../../custom_components/roomba_plus/mission_archive.py).

### None means unknown, never zero

A value the robot does not report stays empty. A zero would enter averages and the search for unusual
missions as if it had been measured.

The other way round, some robots report 0 for "unknown". `sqft: 0` at the end of a Classic mission is
stored as unknown, because a value that is there would keep the cloud's area out.

**Seen on:** 980 with a NiMH battery: `sqft: 0` after missions of several hours.

### Rooms asked for and rooms cleaned are kept apart

`zones` are the rooms the mission was sent to, `last_cleaned_rooms` the rooms it cleaned. Where the
second list comes from is in `rooms_source`:

| `rooms_source` | The rooms are |
|---|---|
| empty | those room tracking or the robot's position saw |
| `requested` | those asked for; nothing observed them |
| `awaiting_cloud` | not known yet. What tracking guessed is in `tracked_rooms` |
| `cloud` | those the cloud's timeline lists |
| `tracked` | what tracking guessed; the cloud's timeline lists no rooms for the mission |

`awaiting_cloud` is for a robot that never reported a drive between rooms, on a mission with several
rooms and with a cloud account: tracking then only went by the clock. After 24 hours without an answer from the cloud, the guess is shown.

The first source that has an answer decides which rooms a mission cleaned:

1. the rooms of the cloud's timeline; if it lists rooms and none is done, no room was cleaned
2. the list from the Prime history
3. nothing while the mission is `awaiting_cloud`
4. no room, when the mission was cancelled and the cloud gives 0 for its running time and its area
5. the rooms stored with the mission

A room skipped by command is not in the list, even when the cloud reports some floor for it.

**Seen on:** Braava jet m6; its guess named two of five rooms, and the cloud confirmed neither.

**Code:** `_note_where_the_rooms_come_from` in [`mission_end.py`](../../custom_components/roomba_plus/mission_end.py), `_record_room_names` in
[`mission_store.py`](../../custom_components/roomba_plus/mission_store.py).

### A room id belongs to its map

The same id is another room on another map. So a mission's rooms get their names from the map it ran on
(`pmaps_info`), and what is kept per room has the key `<map id>/<region id>`. The names are looked up when
they are shown, so a room renamed in the app has its new name in old missions too.

A mission without a map is named from the active map. When the names are written into a record, a mission
that names its map gets names only from that one. If the map is gone, the record keeps what it has: a wrong
name would replace a right one for good.

**Tried before:** naming everything from the active map. Rooms of the other floors showed up as numbers and
counted as rooms never cleaned.

**Seen on:** S9+ with four maps.

**Code:** `store_rooms_from_timelines`, `_record_region_map`, `region_last_cleaned` in [`mission_store.py`](../../custom_components/roomba_plus/mission_store.py).

### Recharging is counted once

A Classic robot reports the recharge in one of two ways: as minutes in `rechrgM` while it is in
`hmMidMsn`, or not at all, and then it stands in `charge` with the cycle open and `rechrgTm` set. The
robot's own figure wins, and the time on the dock counts only without it. `charge` without `rechrgTm`
means that the bin is being emptied or is full, and is no recharge.

**Seen on:** i7, 7 minutes on the dock with a full bin ([`classic_i7_plain_dock_recharge_bin_full.json`](../../tests/fixtures/recordings/classic_i7_plain_dock_recharge_bin_full.json)).

**Code:** `_note_reported_recharge`, `_note_recharge_on_dock` in [`callbacks.py`](../../custom_components/roomba_plus/callbacks.py).

### nPicks does not prove that the robot was lifted

`npicks_delta` is stored because it goes with missions that went wrong. What the robot counts there is
not known. On an i3, eight of ten increases had no wheel drop, six of these fell into the time around
docking, and putting the robot on its dock by hand did not raise it. Do not tell a user "was lifted"
because of it. The field `robot_lifted` in the REST answer and in the event is named so for historical
reasons.

### A mission is stored once

The same mission can arrive several times, and from two sides. What makes two records one mission:

| Case | Rule |
|---|---|
| the robot repeats the end | same start, ends at most 2 minutes apart: only what is new is added, no second event |
| a part after a recharge (900 series) | same start, later end: a record of its own, with `_r1`, `_r2` … in its id |
| stored twice here under two ids | start and end each at most 2 minutes apart |
| stored here and taken from the cloud | ends at most 2 minutes apart; or starts at most 2 minutes apart, and the cloud's end at most 30 minutes later than the one here |

The last rule does not insist on equal ends. The cloud closes a mission at its error, while a 980 reports
the end hours later: 263 minutes here, 110 there. The other way round, a j7+ was lifted off its dock for
three minutes, and the cloud closed the mission later. The local record stays, and the cloud's copy fills
its gaps.

Runs of less than a minute are never paired: a 980 writes such runs right before real ones.

**Tried before:** pairing with the cloud by the end time alone. It stored every mission that ended in an
error twice.

**Seen on:** 980 (19 missions stored twice), j7+, #286.

**Code:** `async_append`, `update_terminal_fields`, `_same_mission`, `_cloud_twin` in [`mission_store.py`](../../custom_components/roomba_plus/mission_store.py).

## What the cloud adds

**Applies to:** Classic robots with an iRobot account.

### The cloud is asked at fixed times

Its report of a mission arrives minutes after the end. Roomba+ asks a minute after the end, and then,
only while the report is missing, after 2, 4, 8, 15, 30 and 45 minutes. After that the next daily refresh
brings it. `roomba_plus_mission_reported` says that the report is there.

On a Smart Map robot the report has arrived when the timeline is there. A 900-series robot never gets a
timeline, so its `durationM` tells.

**Tried before:** asking right when the mission ends. The report is never there yet. Asking at
90 seconds and then only after 11 minutes. A script that waits for the report before it sends the next robot stood still that long.

**Seen on:** 980: 74 of 74 missions without a timeline.

**Code:** [`cloud_catch_up.py`](../../custom_components/roomba_plus/cloud_catch_up.py).

### The report must belong to the mission that ended

When the asking starts, the newest record is usually still the mission before. A timeline that arrives
for that one says nothing about this one. So Roomba+ remembers the newest record and its state, and waits
for a newer one. The remembered record counts only if it ended when the asking started.

If the next mission ends before the report is there, the asking starts anew for that one. The report of
the first usually comes along with it: `roomba_plus_mission_reported` is then sent late for it, with its id
and its end, but without rooms, since the store answers only for the newest mission.

**Tried before:** looking whether the newest record has a timeline, whichever record that is. A report for
the mission before then counted for this one, and its rooms stayed unknown.

**Code:** `CloudCatchUp` in [`cloud_catch_up.py`](../../custom_components/roomba_plus/cloud_catch_up.py).

### The cloud fills gaps and rarely corrects

A value that is there is not overwritten. The result changes only where the messages of the robot are
known to be wrong, and only once per mission:

| Here | The cloud says | Becomes |
|---|---|---|
| `stuck` | error 224: the robot could not find its place on the map and did not start | `error` |
| `completed`, `stuck_and_resumed` | battery empty (`bat`) | `error` |
| `completed`, `stuck_and_resumed` | cancelled, by the user or the robot | `cancelled` |
| `stuck_and_abandoned` | it carried on after it was stuck | `stuck_and_resumed` |
| `cancelled` from the counters | another known result | the cloud's |

`stuck_and_abandoned` stays when the cloud says cancelled: the robot had stopped before the user did.

**Code:** `_merge_cloud_fields` in [`mission_store.py`](../../custom_components/roomba_plus/mission_store.py), `classify_mission_result` in [`mission_rules.py`](../../custom_components/roomba_plus/mission_rules.py).

### The cloud's times replace a lost start

The times of a record are the robot's. A 900-series sets `mssnStrtTm` to 0 in its last message; if the start
is not known, the mission begins and ends at the same moment and took 0 minutes. Only such a record takes
start, end and duration from the cloud, when the two starts are more than 5 minutes apart. The other
fields, the area among them, are taken whether or not the times were right.

**Tried before:** taking the area together with the times. No mission with right times ever got an area.

**Code:** `backfill_from_cloud` in [`mission_store.py`](../../custom_components/roomba_plus/mission_store.py).

### Missions nobody saw are taken from the cloud

If Home Assistant was not running, a mission has no record. It is taken from the cloud's history when it
ended at least 10 minutes ago and no local record belongs to it, and not from before Roomba+ was set up or
its oldest record. Values only a running mission knows stay empty. `roomba_plus_mission_completed` is not
fired.

**Code:** `adopt_missing_from_cloud` in [`mission_store.py`](../../custom_components/roomba_plus/mission_store.py).

## Prime

**Applies to:** Prime robots.

### Start and end are read from the robot's state

A mission starts when `cycle` leaves `none`, except for `evac`, and ends when it is `none` again. The first message after setup
is no start: nobody saw one.

A drive home on its own has the cycle `dock`, coming from `none`, with the number of the finished mission. It is no mission, and
shared entities read `none` for it.

The history is read when the robot charges, and also when `nMssn` has changed. Messages get lost, and a mission whose `charge` was
missed would otherwise be missing for up to six hours.

With a new number the path on the map is cleared, whatever the phase. A pause keeps the number and so the path.

**Tried before:** clearing the path only in the phase `run`. A robot may send its state only around the edges of a mission,
and four missions lay on one map.

**Seen on:** Roomba Mini: `clean`, `dock`, `none` at the end of a mission, and `none`, `dock`, `none` when it was sent home three
minutes later.

**Code:** `_note_mission_start`, `_note_phase_for_timer` in [`prime_coordinator.py`](../../custom_components/roomba_plus/prime_coordinator.py).

### The history is compared, not appended

Prime has no message with a finished mission. Roomba+ reads the history when a mission ends and every six
hours, and each answer holds the last missions again. A mission is stored when its id is not known yet.
All stored ids are compared, not only those of the last days: an old mission without a start time would
otherwise count as new each time.

An entry without an id gets one from its number and its start. A mission stored by an earlier version
without its rooms, its command or a known result gets them from the same entry, read again.

Reading and storing happen under a lock per robot. Home Assistant does not keep two refreshes of a
coordinator apart, and two at once would store each mission twice.

**Code:** `_async_sync_locked` in [`prime_mission_sync.py`](../../custom_components/roomba_plus/prime_mission_sync.py).

### The result comes from the robot's code

`done_code` is translated by a table in `prime_mission_sync.py`. A code that is not in it gives
`unknown`, not a guess, and is filled in later when the table knows it. The codes are in mixed case
(`returnHomeEnd`), so the exact form is looked up first.

A mission ended by quiet hours or by a time window is `completed`. One that stopped for its battery is
`cancelled`.

A mission without an error code of its own gets the first error of its timeline.

**Seen on:** one robot with 49 missions: no error code on any mission, 111 errors in their timelines.

### The rooms of a Prime mission come from its timeline

Prime's cloud gives no time estimates for a room, so the measured times are all there is. Three fields
answer three questions, for rooms and zones:

| Field | What it says |
|---|---|
| `rooms_cleaned` | the rooms that count as cleaned, by the rule of Classic. An empty list means none, a missing one means unknown |
| `room_ended_at` | when the robot was done with each of them |
| `room_durations_sec` | how long it was in each, all visits added up. The estimates learn from it, so rooms not cleaned and visits of a few seconds are not in it |

A room the robot reports as skipped is not cleaned, even if some of its floor was.

**Seen on:** Roomba Mini, status 7 for a skipped room.

**Code:** `prime_entry_to_record`, `_skipped_rooms` in [`prime_mission_sync.py`](../../custom_components/roomba_plus/prime_mission_sync.py), `region_visits` in
[`room_times.py`](../../custom_components/roomba_plus/room_times.py).

### Emptying the bin is not a mission

Emptying the bin from the app is in the history as a mission, "done", without running time. It is kept
in the archive and not in the mission store, where it would count as a cleaning. A mission with an explicit
running time of 0 has cleaned nothing, even if it names an area: the robot repeats the area of the
mission before.

**Seen on:** Roomba Mini, #286.

### One event for new missions, not for old ones

`roomba_plus_mission_completed` is fired once per reading that found new missions, and describes the
newest. `missions_added` says how many there were. The first reading after setup brings the whole
history, which is why `roomba_plus_mission_result` is fired only when exactly one was added.

**Code:** `_mission_completed_payload` in [`prime_mission_sync.py`](../../custom_components/roomba_plus/prime_mission_sync.py), [`mission_result.py`](../../custom_components/roomba_plus/mission_result.py).

## Figures over many missions

**Applies to:** all robots.

Each figure has one function in `mission_statistics.py`, which the sensors and the REST API use. Classic
gives it the missions of the cloud's history, Prime those of the mission store. What happened within a
mission is read in one place as well, `mission_timeline.py`: when a room is finished, when it counts as cleaned and
when a visit to it is over. A figure the missions do not give is None.

---

[Development](README.md) · [Architecture](../ARCHITECTURE.md) · [Documentation home](../README.md)
