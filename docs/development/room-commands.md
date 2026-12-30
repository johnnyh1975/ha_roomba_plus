[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Room commands

# Asking a robot for rooms

How the name of a room becomes a command the robot understands: which rooms are offered, what their ids
mean, and which map and map version go out.

**Applies to:** Classic robots with a Smart Map, and Prime robots. Where the two differ, the rule says so.

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| see a real command | [A command, field by field](#a-command-field-by-field) |
| know why a room is missing from a list, or has another name | [Which rooms are offered](#which-rooms-are-offered) |
| read an id such as `map-1/zid_4` | [What an id says](#what-an-id-says) |
| know why a robot refuses with error 224 | [The map and its version](#the-map-and-its-version) |

What happens once the robot runs is in [Rooms](rooms.md). How to use the actions is in
[Clean rooms and zones](../guides/clean-rooms.md).

## How it works

Every action and entity that cleans rooms asks one of two backends in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py), `ClassicRoomCleaning` or
`PrimeRoomCleaning`, and does not know which one it has. Both answer two questions: which rooms are there,
and clean these.

```mermaid
flowchart LR
    A["Names"] --> B["available_rooms:<br/>name to id"]
    B --> C["match_room_names"]
    C --> D["clean_rooms:<br/>one map, its version"]
    D --> E["The command"]
    S["Home Assistant's areas"] --> G["clean_segments"]
    G -- Prime --> D
    G -- Classic --> E
```

A robot without a backend cannot clean rooms (`async_get_room_cleaning_backend` returns `None`). A Classic
robot has one when it has a Smart Map and any room names at all, given in Roomba+ or read from the account.
A Prime robot always has one.

### A command, field by field

A j7 is sent to four rooms by the iRobot app, from
[`classic_j7_zone_app.json`](../../tests/fixtures/recordings/classic_j7_zone_app.json). Roomba+ builds the same.

| Field | Value | What it says |
|---|---|---|
| `command` | `start` | |
| `ordered` | 1 | clean them in this order |
| `pmap_id` | `map-1` | the map; there is room for one only |
| `user_pmapv_id` | `240325T075103` | the version of that map |
| `regions[].region_id` | `23`, `24`, `21`, `25` | the rooms, by their numbers on that map |
| `regions[].type` | `rid` | a room; a zone is `zid` |
| `regions[].params` | `noAutoPasses` true, `twoPass` false | one pass |

A Prime robot has `p2map_id` instead of `pmap_id` and gets no version. The fields of its commands are
described in roombapy-prime, in
[docs/protocol/commands.md](https://github.com/johnnyh1975/roombapy-prime/blob/main/docs/protocol/commands.md).

## Before you change something

| To change … | Function | Tests |
|---|---|---|
| how a typed name finds its room | `match_room_names` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py) | `TestRoomNameMatching` in [`test_room_cleaning.py`](../../tests/test_room_cleaning.py) |
| the rooms and names of a Classic robot | `available_rooms` of `ClassicRoomCleaning` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py) | `TestTheSameRoomOnTwoMaps`, `TestARenamedRoomCanBeCleanedByItsNewName`, `TestStoredZonesSurviveWithoutCloud` in [`test_room_cleaning.py`](../../tests/test_room_cleaning.py) |
| the rooms and names of a Prime robot | `available_rooms` of `PrimeRoomCleaning`, `_current_rooms` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py) | `TestPrimeAvailableRooms`, `TestRoomsMergedAwayAreNotOffered`, `TestTwoFloorsAndTwinRooms` in [`test_room_cleaning.py`](../../tests/test_room_cleaning.py) |
| which maps are offered | `_maps_to_offer` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py) | `TestOnlyTheMapTheRobotCanReach` in [`test_room_cleaning.py`](../../tests/test_room_cleaning.py) |
| zones | `clean_rooms`, `get_segments` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py) | `TestAZoneReachesTheRobotAsAZone`, `TestClassicZonesGoOutAsZones`, `TestAZoneCarriesItsMap` in [`test_room_cleaning.py`](../../tests/test_room_cleaning.py) |
| the areas of Home Assistant | `get_segments`, `clean_segments`, `classic_segment_ids` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py) | `TestAdamvigsRoomsAndZones`, `TestClassicCleanSegments`, `TestPrimeOffersZonesForAreaMapping` in [`test_room_cleaning.py`](../../tests/test_room_cleaning.py) |
| the map version | `resolve_user_pmapv_id` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py) | `TestOneVersionForEveryRoomCommand`, `TestAScheduleGivesWayToANewerMap`, `TestAVersionThatFailedIsPassedOver` in [`test_room_cleaning.py`](../../tests/test_room_cleaning.py) |
| mode, passes, suction, wetness per room | `region_modes`, `classic_region_start`, `prime_region_start` in [`commands.py`](../../custom_components/roomba_plus/commands.py) | `TestRegionModes`, `TestClassicRegionStart`, `TestPrimeRegionStart` in [`test_commands.py`](../../tests/test_commands.py) |
| the names of the rooms in a command | `CommandRegionNames` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py) | `TestCommandRegionNames` in [`test_room_cleaning.py`](../../tests/test_room_cleaning.py) |

`TestARoomCleanFromTheActionToTheRobot` in [`test_room_cleaning.py`](../../tests/test_room_cleaning.py) runs from the action to the message the robot gets.

## Which rooms are offered

### Only the map the robot is on is offered

A robot cleans the map it stands on. It accepts a start for another one, fails to find its place, and stops
with error 224 or 69. So with several maps the rooms come from the first of these that is known:

1. the map chosen in Roomba+, where the robot has a select for it
2. the map the robot is on: what it says itself (Prime), else the last one it named
3. for a Classic robot, which never says: the map of its last command, since it went back to the dock there
4. all maps

**Tried before:** the cloud's active map as the place of the robot. It is the map updated last: after two
missions on another floor it was still the same.

**Seen on:** i7+ with a second map in another house, three starts with error 224; a Braava with two maps.

**Code:** `_maps_to_offer`, `where_the_robot_is` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py).

### The name shown is the name understood

Every name that Roomba+ shows for a room has to work in an action. Typed names are compared without regard to
case first, then without accents ("kuche" for "Küche"), then as an id. There is no guessing at similar names:
the wrong room cleaned is worse than "unknown room".

On a Classic robot the names come in this order, and the first one to have a name keeps it:

1. what the room select shows for the active map, names given in Roomba+ last
2. names stored in Roomba+, which need no account
3. the account's own names for the active map
4. the rooms and zones of the other maps that are offered

A name given in Roomba+ is added to the account's name and does not replace it, so older automations go on
working.

**Seen on:** i8+, #292: a stored "Living Room" took the name from the account's one, and that room could not
be cleaned at all.

**Code:** `match_room_names`, `available_rooms` of `ClassicRoomCleaning` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py).

### Two rooms with one name stay two rooms

- **On two maps**, the name belongs to the room on the map the robot is on. The other one is reached by its id.
- **On one map** (Prime), the second one is shown with its number: "Bedroom (7)".

**Seen on:** #321, two Prime maps.

**Code:** `_same_name_rooms`, `zones_by_name` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py).

### A Prime map lists its regions in two places

`rooms_metadata` has the rooms with the names the user gave them, but not every name and, on some accounts, no
zones. The document of the map's version has all regions. Both are read, and the first wins.

A room that is in the metadata and not in the version was merged with another one in the app, and is not
offered. That is decided by the id, since the version may hold rooms without a name.

If nothing can be read, the last list that could be is used, then the names already known, but those only on an
account with one map: they do not say which map they belong to.

**Seen on:** #278, rooms merged in the app; Y351020: five named rooms, none of them in the metadata.

**Code:** `available_rooms` of `PrimeRoomCleaning`, `_named_regions_across_maps`, `_current_rooms` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py).

## What an id says

### An id carries its map and its type

Rooms are numbered per map, and zones separately from rooms: two floors both have a room 1, and one map can
have a room 5 and a zone 5. A bare number does not say which one is meant.

| Form | Means | Used by |
|---|---|---|
| `12` | room 12 of the active map | Classic rooms |
| `zid_3` | zone 3 of the active map | Classic zones |
| `<map>/12`, `<map>/zid_3` | the same on a certain map | Prime, always; Classic, other maps |
| `<map>_12`, `<map>_zid_3` | the same as a segment of Home Assistant | Classic |
| `rid_<map>/12`, `zid_<map>/3` | the same as a segment of Home Assistant | Prime |

A bare number that two maps have is refused. A map id can contain `_`, so a Classic segment is compared with
the known maps and never split at the underscore.

**Tried before:** the map and the type in tables beside the bare number. A room 5 upstairs went out as the zone
5 downstairs, and a zone of 9 square feet was cleaned instead of the hallway with the same number.

**Code:** `match_room_names`, `clean_rooms`, `_room_id_for_segment` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py).

### A zone goes out as a zone

The robot looks up `rid` and `zid` separately. A zone sent as a room is accepted, not found, and reported as
completed after a minute without any floor cleaned.

On a Prime map the robot says which regions are zones (`region_type`). A region that does not say is a room.

**Seen on:** Prime, zone 100 on a map with rooms 10 to 19: 71 seconds, no area.

### Home Assistant's areas are kept working

Home Assistant stores which segment belongs to which area and asks for the list again later. Both times it has
to be the same list, or it reports that the segments have changed. So the check uses the functions that make
the list, for the maps the saved ids name.

After a new mapping run rooms can have new numbers. A saved segment whose number is gone is looked up by the
name given to it in Roomba+; without one it is skipped, with a warning.

Without an iRobot account the list is made of the names stored in Roomba+, with the same ids. They are sent as
they are, since there is nothing to compare them with.

**Code:** `classic_segment_ids`, `classic_room_segments`, `clean_segments` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py).

## The map and its version

### One command goes to one map

A command has one field for the map. Rooms from two maps in one call are refused, since their numbers would
mean other rooms there.

A command without a map is refused as well. One robot accepted a room command without a map and cleaned the
whole house.

Where the caller gives bare ids, a Prime robot's own map counts, then the one map all the ids are on, then the
only map there is. A map the robot names that the account does not have is ignored.

**Seen on:** Combo 105, without a map id.

**Code:** `clean_rooms`, `_region_to_map` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py).

### The wrong floor is a warning, not a refusal

If the robot was last seen on another map, the log says so and the command goes out. Somebody may have carried
the robot, and what is known about its place is often old.

**Code:** `clean_rooms`, `clean_segments` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py).

### The version must be the one the robot committed to

A Classic robot refuses a map with a version that does not belong to it, or is not committed: it takes the
start, reports error 224 and stays on the dock. After every mission it reports a new version of its own in
`pmaps`, and that is the wrong one.

The version comes from the first of these that has one for this map:

1. a version the user made in the app, if it is newer than the newest one stored and that is in a schedule
2. the newest one stored in a favorite or a schedule
3. the committed version in the cloud
4. the one in the robot's last command, unless that ended in error 224
5. the robot's own

A version that has just failed with error 224 is passed over. If no other is known, none is sent: the robot
then takes the start.

Rooms, areas, schedules, favorites and repeated commands all ask here. A command with zones only carries no
version, and neither does the button of a Smart Map zone: they work without. A Prime robot needs no
version; it makes new ones every few seconds while it cleans.

**Tried before:** each sender its own order, the active map's version for every map, and the failed version
again because nothing better was known.

**Seen on:** #183; i7+ with two maps; j8+, #294: a room with a version from October failed every time, without
one it started.

**Code:** `resolve_user_pmapv_id`, `refresh_command_version` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py), `committed_pmapv_id` in [`cloud_coordinator.py`](../../custom_components/roomba_plus/cloud_coordinator.py).

### A robot that works on its map takes no rooms

While a robot saves its map (`notReady` 39) or loads it again (68), it accepts a start and drops it. So the start
is refused, with the reason. It takes seconds and comes after a mission and after a stop.

`notReady` is a value and not a bit mask.

**Tried before:** 67. That is a robot whose camera board has failed, so its owner was told to wait for the map, and
a start during the real map work was lost.

**Seen on:** i7, j7 and j9, in the recorded missions.

**Code:** `_raise_if_map_updating` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py).

## What else a start carries

### The caller's choice wins, then the select, then the robot's own

This holds for the cleaning mode, and on a Prime robot for suction and pad wetness. One mode given holds
for every room. A room that only mops gets no suction, and one that only vacuums no wetness.

The passes of Home Assistant's areas on a Classic robot are the exception: they always go out as automatic
(`noAutoPasses` false), whatever the robot is set to. `noAutoPasses` true once caused error 224 there.

**Code:** `region_modes`, `region_suction`, `region_wetness` in [`commands.py`](../../custom_components/roomba_plus/commands.py), `_send_region_command` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py).

### What cannot work is refused, not dropped

A pad wetness the robot does not have, or a Prime start that a fault of the robot rules out, is an error with
its reason. A start that ignores the choice would look like success. A value that this generation has no field
for is accepted and left out, so that callers need not know the generation.

**Code:** `_checked_pad_wetness`, `raise_if_prime_start_blocked` in [`room_cleaning.py`](../../custom_components/roomba_plus/room_cleaning.py), `prime_start_refusal` in [`mission_rules.py`](../../custom_components/roomba_plus/mission_rules.py).

---

[Development](README.md) · [Rooms](rooms.md) · [Missions](missions.md) · [Documentation home](../README.md)
