[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Data from the cloud

# Data from the cloud

What Roomba+ reads from the iRobot cloud for a Classic robot, when, and which of its maps and versions count.

**Applies to:** Classic with an iRobot account. Only Smart Map robots have maps and favorites there. For Prime, see
[Prime robots](prime-robots.md). How the login works is in [The iRobot account](account.md).

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| know when the cloud is asked | [When it is asked](#when-it-is-asked) |
| know which map a room comes from | [Which map](#which-map) |
| know why a version was sent | [Which version](#which-version) |

## Before you change something

| To change … | Function | Tests |
|---|---|---|
| what is read, and what a failure costs | `_async_update_data` in [`cloud_coordinator.py`](../../custom_components/roomba_plus/cloud_coordinator.py) | `TestCloudUpdate`, `TestUpdateFailureSuppression`, `TestAgainstTheFakeCloud` in [`test_cloud_coordinator.py`](../../tests/test_cloud_coordinator.py) |
| when it is asked again | `_note_room_outlines`, `_hold_logins` in [`cloud_coordinator.py`](../../custom_components/roomba_plus/cloud_coordinator.py) | `TestPollInterval`, `TestRoomOutlinesAreAskedAgain` in [`test_cloud_coordinator.py`](../../tests/test_cloud_coordinator.py) |
| which map is shown | `displayed_pmap` in [`cloud_coordinator.py`](../../custom_components/roomba_plus/cloud_coordinator.py) | `TestWhichMapTheFloorPlanShows` in [`test_cloud_coordinator.py`](../../tests/test_cloud_coordinator.py) |
| which version counts | `_committed_version` in [`robot_map.py`](../../custom_components/roomba_plus/robot_map.py) | `TestTheCommittedVersionIsTheActiveOne`, `TestARobotMadeVersionIsNotSent` in [`test_robot_map.py`](../../tests/test_robot_map.py) |
| how requested positions are turned | `umf_position_turn` in [`cloud_coordinator.py`](../../custom_components/roomba_plus/cloud_coordinator.py) | `TestHowFarTheAppTurnedTheMap`, `TestTheRobotsOwnMapVersion` in [`test_cloud_coordinator.py`](../../tests/test_cloud_coordinator.py) |

## When it is asked

What the robot does comes from the robot. The cloud has the missions once they are over, and the maps, which change when
somebody edits them. So it is asked at setup, after a mission, and once a day.

| It is asked sooner … | after |
|---|---|
| when nothing was read since the start | 10 minutes |
| when the map came without the outlines of its rooms | 10 minutes, up to six times in a row |
| when the account is locked | an hour |

For two minutes after a good answer, a failed one changes nothing: the entities stay available.

**Seen on:** three robots without rooms after a restart, since the network came up later than Home Assistant. i7+: the way on an
empty picture until the next mission, since one request for the outlines had failed.

**Code:** `_async_update_data`, `_note_room_outlines` in [`cloud_coordinator.py`](../../custom_components/roomba_plus/cloud_coordinator.py).

### One bad answer costs only itself

An answer that cannot be read leaves its own part empty: a history does not take the rooms with it, and one mission not the
others. But when the cloud cannot be reached, the whole read counts as failed, so that the last data stay. An
empty history would replace them.

Automations and part counters do not exist for every account. That is no fault, and none is logged as one.

**Tried before:** one error for all. With a history that could not be read, every room and favorite was gone.

**Code:** `_async_update_data`, `_read_missions` in [`cloud_coordinator.py`](../../custom_components/roomba_plus/cloud_coordinator.py).

### Without the cloud, what it said last counts

The rooms, maps, favorites and outlines are stored. If the first read fails, the robot is set up with them, and
`maps_read_at` says how old they are. The outlines also stay when only their request fails and the version is the same: a version
never changes.

The figures about missions then come from the stored missions the cloud had completed.

**Code:** `async_load_stored_maps`, `_outlines_still_valid`, `missions` in [`cloud_coordinator.py`](../../custom_components/roomba_plus/cloud_coordinator.py), [`cloud_map_store.py`](../../custom_components/roomba_plus/cloud_map_store.py).

## Which map

An account can hold several maps per robot, also old ones, and in any order. Three questions have three answers:

| Question | Answer |
|---|---|
| Whose rooms does a name in a command mean? | those of the *active* map: the one with the newest version |
| Which map is drawn? | the one the last command went to, unless it ended in error 224; else the active one |
| Whose rooms did a mission clean? | those of the map the mission names |

The active map is the one edited last. It does not say where the robot is: two missions on another floor did not change
it.

For the last question the rooms of all maps are kept, by map. With only one map, a mission that names none belongs to it. With several, it
belongs to none: its room 1 could be any of theirs. Rooms and zones are kept apart too, since both can have number 21.

A room's id is in `region_id` or in `id`, depending on the account.

A record of the cloud becomes a `CloudMap` with a `MapRegion` for each room and zone, which knows its map and the times the cloud is sure of; `robot_maps(state)` and
`prime_maps(shadow)` give the lists the robots send themselves. Only `robot_map.py` knows the keys, and
`scripts/check_package_rules.py` refuses `active_pmapv_details` and `p2maps` elsewhere.

**Seen on:** S9+ with four maps, whose old missions showed numbers for rooms of the other maps. Braava with two maps.

**Code:** `newest_map` in [`robot_map.py`](../../custom_components/roomba_plus/robot_map.py),
`displayed_pmap`, `ran_on_map`, `regions_by_pmap`, `region_names_by_type` in [`cloud_coordinator.py`](../../custom_components/roomba_plus/cloud_coordinator.py).

### The maps are read once

`coordinator.maps` keeps what `read_maps` made of the last answer until another one is there. Entities ask for the
rooms and the active map with every message of the robot, about 44 times each; reading the records every time took
more than half of the time Roomba+ needs for a message. A new answer is a new list, so code that changes the records
of the maps in place would not be seen.

**Code:** `maps`, `map_with_id` in [`cloud_coordinator.py`](../../custom_components/roomba_plus/cloud_coordinator.py).

## Which version

After each mission the robot saves its map as a new version, and the cloud often makes that one the active one. A room command
with it fails with error 224, and the rooms drawn by the user may be missing in it. So for a map the first of these
counts:

1. the active version, unless the robot made it: `creator` is "robot", or it is "cloud" and the id is that of `robot_pmapv_id`
2. `user_pmapv_id` of the map
3. `last_user_pmapv_id`
4. the active version after all

The outlines are read for the same version. Where this stands among the other sources of a version is in
[Room commands](room-commands.md#the-version-must-be-the-one-the-robot-committed-to). Whether rooms were renamed or divided is told by the
user's version only (`user_map_versions`).

**Tried before:** the active version first, whoever made it.

**Seen on:** j7+, i-series #183, two S9+ with three maps, i7+. Each time the app and the favorites used the user's version.

**Code:** `CloudMap.version`, `cloud_map_of` in [`robot_map.py`](../../custom_components/roomba_plus/robot_map.py).

### The robot answers in the map it saved itself

A map can be turned in the app. The rooms in the cloud stay as they were, but the positions the robot answers with are turned,
once it has saved a version with that turn. The header of a version names two angles, the user's and the robot's, and their
difference is the turn.

So the angles are taken from the robot's own version, which is read once for this. Without it, those of the version drawn
count. That the robot answers in its own version is **assumed** from two downloads of one robot. Where it is wrong, the
user sets the turn.

**Tried before:** the angles of the version drawn. They were the same before and after the robot had taken over the turn, and
the way lay a quarter turn off.

**Seen on:** an i-series with lewis firmware: 4.7163 and 3.1454.

**Code:** `umf_position_turn`, `requested_position_turn`, `_robot_version_orientation` in [`cloud_coordinator.py`](../../custom_components/roomba_plus/cloud_coordinator.py).

---

[Development](README.md) · [The iRobot account](account.md) · [Room commands](room-commands.md) · [Documentation home](../README.md)
