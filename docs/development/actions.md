[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Actions

# Actions

What an action checks before it sends something, and how Roomba+ notices that the robot did nothing.

**Applies to:** Classic and Prime robots; a rule for one of them says so. What each action does for a user is in the
[reference](../reference/actions.md). Rooms, zones and maps of a command are in [Room commands](room-commands.md), a start that waits for the
battery in [Starts that wait](waiting-starts.md).

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| add an action or a field | [What an action takes](#what-an-action-takes) |
| know why a command is sent twice or reported | [Did the robot do it?](#did-the-robot-do-it) |
| know which rooms an action picks by itself | [Rooms the action chooses](#rooms-the-action-chooses) |
| know what a backup holds | [Backups](#backups) |

## Before you change something

| To change … | Where | Tests |
|---|---|---|
| the fields of an action | `async_register_services` in [`services.py`](../../custom_components/roomba_plus/services.py), [services.yaml](../../custom_components/roomba_plus/services.yaml) | `TestServicesRegistration` in [`test_services.py`](../../tests/test_services.py), [check_service_schemas.py](../../scripts/check_service_schemas.py) |
| how names are read | `_unwrap_stringified_list`, `_matched_rooms` in [`services.py`](../../custom_components/roomba_plus/services.py) | `TestAListThatArrivedAsText`, `TestUnwrapStringifiedList` in [`test_services.py`](../../tests/test_services.py) |
| what is set per room | `_async_clean_rooms_via_backend` in [`services.py`](../../custom_components/roomba_plus/services.py) | `TestPerRoomOptionsCoverAllFour`, `TestRoomsAndZonesTakeTheSameOptions` in [`test_services.py`](../../tests/test_services.py) |
| the watch over a command | `_async_warn_if_swallowed`, `async_send_watched` in [`services.py`](../../custom_components/roomba_plus/services.py), [`command_watch.py`](../../custom_components/roomba_plus/command_watch.py) | `TestASwallowedCommandIsReported`, `TestSendWatched` in [`test_services.py`](../../tests/test_services.py), [`test_command_watch.py`](../../tests/test_command_watch.py) |
| the rooms that are overdue or dirty | `async_handle_clean_overdue_rooms`, `async_handle_auto_clean_dirty_rooms` in [`services.py`](../../custom_components/roomba_plus/services.py) | `TestCleanOverdueRooms`, `TestAutoCleanDirtyRooms`, `TestRouteOptimizeOrder` in [`test_services.py`](../../tests/test_services.py) |
| what is in a backup | `_BACKUP_STORES`, `_NOT_BACKED_UP` in [`services.py`](../../custom_components/roomba_plus/services.py) | `TestEveryStoreIsDecidedForTheBackup` in [`test_services.py`](../../tests/test_services.py) |

## What an action takes

### A field stands in three places

In `services.yaml`, where Home Assistant's dialog finds it, in the schema, which lets it through, and in the handler, which reads it. One missing in
the schema is offered and then refused with "extra keys not allowed". `scripts/check_service_schemas.py` compares them.

Two more things only show through the real service registry, so test through it: a handler gets one argument, the call,
and has `call.hass`. And only an action that returns a dictionary may be registered with a response.

**Seen on:** `clean_zone` with a cleaning mode; `create_backup`, which failed at each call from Home Assistant while its tests passed.

**Code:** `async_register_services` in [`services.py`](../../custom_components/roomba_plus/services.py).

### Names are taken as people write them

| Written | Read as |
|---|---|
| a list | the list |
| a template in quotes, which arrives as the text `['Kitchen', 'Hall']` | the list in it |
| `Kitchen, Hall` | two rooms, if the whole is no room and each part is one |

The schema tries the list before the text. The other way round, a list from a template becomes a text with
brackets.

An unknown name is refused, together with everything else in the call: half a clean looks like success. When no room has a
name at all, the message says what to check and gives no cause, because Roomba+ does not know it.

**Code:** `_unwrap_stringified_list`, `_matched_rooms`, `_classic_zone_ids` in [`services.py`](../../custom_components/roomba_plus/services.py).

### A setting per room, else one for all, else the robot's own

A room's own value wins, also when it is `false`. Then comes the value of the call, then nothing, which leaves the robot its own setting. The value
of the call is written to every room, because the lists go by position and a list of one reaches the first room only.

Rooms and zones take the same settings. `clean_room` takes the names of zones as well, and a room wins where both have the same
name.

A mode is a name everywhere and becomes the number of this generation: "vacuum and mop" is 32 on Prime, 6 on Classic.

**Tried before:** `or` between the two values. It turned one pass for a room into two.

**Seen on:** Plus 406 Combo: the name of the mode itself was sent for one room, and the robot stayed on its dock.

**Code:** `_modes_for_backend`, `_async_clean_rooms_via_backend` in [`services.py`](../../custom_components/roomba_plus/services.py).

### What can be refused is refused at once

A start may wait for hours for its battery. Rooms, map and settings are therefore checked before the wait, not when it ends, when only
the log would see it. The command is bound to its robot at the same moment: a call can name several robots.

The state of the robot, however, is noted only when the command goes out.

**Code:** `_async_start_or_wait`, `_rooms_to_wait_for` in [`services.py`](../../custom_components/roomba_plus/services.py).

### Whether a robot can clean rooms is asked of its backend

`async_get_room_cleaning_backend` gives None for a robot that cannot. `map_capability` answers for Classic only, and
refused every Prime robot.

**Code:** `async_get_room_cleaning_backend` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py).

### Quiet hours belong to the household

They are either a window for each day or one moment until which it is quiet. The cloud refuses both together, so the action does too. They hold for
every robot of the account. A time without a zone is one of Home Assistant's zone, not of the computer's.

**Assumed:** that the robot keeps them. One was seen cleaning in its own quiet hours, so the action says so in the log.

**Code:** `async_handle_set_quiet_hours` in [`services.py`](../../custom_components/roomba_plus/services.py).

### An action exists without a robot

The actions are registered when Home Assistant starts, not with an entry. Otherwise an automation could not even be checked while a robot is
away. So an action can name a robot whose entry is not loaded. `service_guard.py` wraps every handler once and refuses such a call before it
runs.

The editor also offers devices, areas, floors and labels. The schema turns them into entities: the robot, or for two actions the switch
of its schedule. This is done in the schema, since a caller that does not wait hears of a refusal only from there.

**Code:** `target_schema` in [`service_guard.py`](../../custom_components/roomba_plus/service_guard.py).

## Did the robot do it?

### A command taken is not a command done

A robot can accept a command, report neither a refusal nor an error, and stay where it is. Known causes are an old map version, a room start away
from the dock, a false cliff on a dark rug, and on Prime the wrong part of the cloud. From outside they look
the same, so Roomba+ watches for the result: does a mission open?

| | Classic | Prime |
|---|---|---|
| waits | 20 s | 60 s, since the state comes through the cloud. **Assumed**; `command_watches` in the diagnostics collects real times |
| looks | every 2 s | every 2 s |

If none opens:

1. When the robot gives no reason and its state is not frozen, the command is sent once more. The user can switch that off.
2. Then follow a line in the log, with the reason if there is one, and `roomba_plus_command_not_delivered`. The action itself has long
   ended, so it cannot fail.
3. Roomba+ goes on looking for five minutes and notes a late start. Nothing more is sent.

When the robot's topic prefix changes meanwhile, the watch ends without a verdict and the entry reloads.

**Seen on:** i3+: a start of rooms was taken 6 of 6 times on the dock and 0 of 2 away from it. Combo 105: confirmed by the cloud, never seen by the
robot. #264: a robot that took no command from any app until CLEAN was pressed.

**Code:** `_async_warn_if_swallowed`, `watch_for_swallowed_command`, `async_send_watched` in [`services.py`](../../custom_components/roomba_plus/services.py), `mission_status` in [`command_watch.py`](../../custom_components/roomba_plus/command_watch.py).

### In an open mission nobody can tell

If a mission is open before the command, it is open after it, taken or not. So nothing is reported. A paused robot does refuse a
start for rooms, and takes `resume`. The state before and after is kept for the diagnostics (`region_starts_in_open_cycle`): one start
that was taken would show how to tell them apart.

**Seen on:** one Classic robot: rooms sent in a pause, no reaction; `resume` three minutes later, at once.

**Code:** `_record_open_cycle_start` in [`services.py`](../../custom_components/roomba_plus/services.py).

### A robot that cleans does not charge

When the battery rises by three points while the phase has stood on `run` for ten minutes, the state no longer follows the robot.
`roomba_plus_state_frozen` is fired once, and nothing is sent again into that state.

**Seen on:** Prime Y351020: 61 hours in `run` with error 48, until its power was cut.

**Code:** `FrozenStateDetector` in [`command_watch.py`](../../custom_components/roomba_plus/command_watch.py).

## Rooms the action chooses

### Overdue and dirty rooms go through clean_room

`clean_overdue_rooms`, `auto_clean_dirty_rooms` and `retry_missed_rooms` pick rooms and hand them to `clean_room`, so names, map and watch are the same
as in any start. They pick by the same rule as the sensor beside them.

| Action | Takes | If there is none |
|---|---|---|
| `clean_overdue_rooms` | overdue rooms, the most overdue first | does nothing: an automation may call it daily |
| `auto_clean_dirty_rooms` | Classic: rooms at or above the home's average dirt, cleaned often enough to know. Prime: the rooms past the robot's own threshold | cleans the whole home |
| `retry_missed_rooms` | the rooms a mission left out, on the map of that mission | is an error |

Which rooms go is decided first, with `max_rooms`. Only then can the order follow the way: from the dock to the nearest room and on from there. The
dirtiest room is not dropped for being far away.

**Code:** `_route_optimize_order`, `_on_the_missions_map` in [`services.py`](../../custom_components/roomba_plus/services.py).

### A favorite is called by its id

Its name can change in the app at any time. It is sent as stored, on both generations, and brings its own map. So it reaches rooms
on a map the robot is not on.

**Code:** `async_handle_run_favorite` in [`services.py`](../../custom_components/roomba_plus/services.py).

## Backups

### A backup holds history, not the present

Every store is on one of two lists, and a test fails for one that is on neither. Left out is what is only true now, such as the running mission or
paused schedules, and what is read or drawn again. Restored weeks later, it would be wrong.

A Prime robot's rooms, schedules and favorites are only in the cloud. A backup reads them as they are now. What could not be read is
named in the file (`incomplete`).

Files are written and packed outside the event loop.

**Code:** `_BACKUP_STORES`, `_NOT_BACKED_UP`, `_async_prime_snapshot` in [`services.py`](../../custom_components/roomba_plus/services.py).

---

[Development](README.md) · [Room commands](room-commands.md) · [Starts that wait](waiting-starts.md) · [Documentation home](../README.md)
