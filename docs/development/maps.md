[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Maps

# Maps

How Roomba+ makes a map for a robot that has none, and rooms with walls and doors from it.

**Applies to:** 900-series, unless a rule says otherwise. Smart Map and Prime robots have a map of their own.

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| know what the coverage grid holds | [The grid](#the-grid) |
| know why there are too many areas, or one has gone | [The areas](#the-areas) |
| know why a door is shown or missing | [The doors](#the-doors) |
| know how walls and rooms are drawn | [The rooms map](#the-rooms-map) |

How positions get here, and which of them are trusted, is in
the page [Positions](positions.md). What users can expect is explained in
[How a 900-series finds its rooms](../explanations/how-rooms-are-found.md).

## How it works

```mermaid
flowchart LR
    P["Positions of<br/>a mission"] --> G["Grid: where the<br/>robot was, 15 cm cells"]
    G --> A["Areas: split at<br/>narrow places"]
    A --> D["Doors: where a<br/>path went through"]
    D --> L["Rooms map: straight<br/>walls, doors, furniture"]
```

| Step | Where |
|---|---|
| Add a mission to the grid | [`grid_store.py`](../../custom_components/roomba_plus/grid_store.py) |
| Divide the floor into areas, find where they touch | [`room_segmentation.py`](../../custom_components/roomba_plus/room_segmentation.py) |
| Keep the areas and their names, find the doors | [`room_seg_store.py`](../../custom_components/roomba_plus/room_seg_store.py) |
| Draw straight walls | [`room_layout.py`](../../custom_components/roomba_plus/room_layout.py) |

## Before you change something

| To change … | Function | Tests |
|---|---|---|
| which cells a mission marks | `update_from_mission`, `_densified` in [`grid_store.py`](../../custom_components/roomba_plus/grid_store.py) | `TestDiskFilledCells`, `TestStampingAlongThePath`, `TestBreaksDecideWhatGetsFilled` in [`test_grid_store.py`](../../tests/test_grid_store.py) |
| what a mission leaves behind, in which order | `_handle_mission_end`, `_feed_learning_stores` in [`image.py`](../../custom_components/roomba_plus/image.py) | `TestMissionEnd`, `TestGridAtMissionEnd` in [`test_image.py`](../../tests/test_image.py) |
| what survives a restart in the middle of a mission | `_consume_pending_checkpoint` in [`image.py`](../../custom_components/roomba_plus/image.py) | `TestMissionCheckpointV282` in [`test_image.py`](../../tests/test_image.py) |
| the search for furniture that moved | `furniture_candidates` in [`grid_store.py`](../../custom_components/roomba_plus/grid_store.py) | `TestFurnitureCandidates` in [`test_grid_store.py`](../../tests/test_grid_store.py) |
| when a robot is often stuck in one place | `stuck_pattern_details` in [`grid_store.py`](../../custom_components/roomba_plus/grid_store.py) | `TestStuckPattern`, `TestTheStuckPatternAges` in [`test_grid_store.py`](../../tests/test_grid_store.py) |
| when areas are worked out anew | `maybe_recompute`, `_grid_changed` in [`room_seg_store.py`](../../custom_components/roomba_plus/room_seg_store.py) | `TestMaybeRecompute`, `TestRoomsWaitForEnoughCoverage` in [`test_room_seg_store.py`](../../tests/test_room_seg_store.py) |
| what happens to an old area | `_match_rooms`, `_settle_unmatched` in [`room_seg_store.py`](../../custom_components/roomba_plus/room_seg_store.py) | `TestIdentityMatchingAcrossRecomputes`, `TestARefutedRoomIsDeleted`, `TestANameSurvivesItsAreaBeingAbsorbed` in [`test_room_seg_store.py`](../../tests/test_room_seg_store.py) |
| what counts as a door | `note_paths`, `_match_doors` in [`room_seg_store.py`](../../custom_components/roomba_plus/room_seg_store.py) | `TestDoorsAndNamedRoomsHold`, `TestDoorDistanceGate` in [`test_room_seg_store.py`](../../tests/test_room_seg_store.py) |
| the walls | `build_layout` in [`room_layout.py`](../../custom_components/roomba_plus/room_layout.py) | `TestStraightWallRules`, `TestStraightWallsOnTheMaintainers980` in [`test_room_seg_store.py`](../../tests/test_room_seg_store.py) |
| the walls of a Smart Map | `polygon_walls` in [`room_layout.py`](../../custom_components/roomba_plus/room_layout.py) | `TestWallsFromRoomPolygons` in [`test_room_seg_store.py`](../../tests/test_room_seg_store.py) |

## The grid

### A mission marks the floor under the robot, not its centre

A position is the middle of the robot. All cells within its radius are marked, and also those along the way
between two positions: at full speed they lie up to 54 cm apart, more than the robot is wide. Without this,
gaps appear, and a gap in a doorway looks like a wall.

Nothing is filled in across a break, where the robot lost its position: it was somewhere else and did not drive
the line between.

**Seen on:** 980, a position every 1.8 seconds.

**Code:** `_disk_filled_cells`, `_densified` in [`grid_store.py`](../../custom_components/roomba_plus/grid_store.py).

### Old coverage fades

With each mission every cell keeps 85 % of its weight, and a visited one gains 0.3, once per mission. Below 0.05
it is dropped. So floor nobody cleans any more goes after a dozen missions, and the grid can shrink.

The share of a room that was cleaned is counted against all cells its outline holds, not only those in the
grid: dropped cells are not there, and every room would be near 100 %.

**Code:** `update_from_mission`, `coverage_by_polygon` in [`grid_store.py`](../../custom_components/roomba_plus/grid_store.py).

### Only a mission sent everywhere can miss a place

A place that was cleaned in at least 18 of 20 missions and then not in three in a row may have furniture on it
now. Only whole-home missions count: one sent to a single room misses every other room.

**Tried before:** counting every mission. Three room missions reported 598 changes in a home where nothing had
moved.

**Seen on:** i7, #246.

**Code:** `furniture_candidates`, `COVERAGE_HISTORY_RULE` in [`grid_store.py`](../../custom_components/roomba_plus/grid_store.py).

### A stuck pattern ages

A place counts as one where the robot is often stuck at the same weekday and hour only from the last 180 days. A
pattern needs many events in one place, so a month would be too short for a robot that runs a few times a week.
The date is the local one, like the weekday and the hour.

**Code:** `stuck_pattern_details` in [`grid_store.py`](../../custom_components/roomba_plus/grid_store.py).

### A mission is counted once, whoever brings it

For a Smart Map robot the grid can be filled from the cloud as well as live. The highest mission number taken in
is kept, and both ways skip what is not above it.

**Code:** `record_processed_nmssn` in [`grid_store.py`](../../custom_components/roomba_plus/grid_store.py).

### A robot that sends no positions has its grid from the cloud

**Applies to:** Smart Map robots.

After each refresh the missions not taken in yet are read from the cloud, a few at a time, oldest first, and turned into the
robot's coordinates. This needs the map to be [aligned](positions.md). Doors do that: a robot without positions gets them from
missions that went from room to room.

The robot was stuck where the cloud says `start_stuck`, `brush_stall_detected`, `wheel_dropped` or `stasis_detected`. `start_evade` is
not one of them: it only drove around something. All of a mission's events get the weekday and hour of its start, as they have no
time of their own.

A mission without a coverage layer is marked as done, or it would be asked for every time.

**Code:** `_async_update_gs_smart_coverage`, `async_align` in [`cloud_refresh.py`](../../custom_components/roomba_plus/cloud_refresh.py).

### The end of a mission has an order

The stores depend on each other, not on values handed on, so the order is the only thing that keeps them right:

1. The part up to the dock is [corrected](positions.md#drift-grows-a-lift-happens-at-once).
2. The saved state of the running mission is deleted, even when there are no positions. What is left would be
   taken in again at every restart.
3. The grid takes the mission, then the outline and the areas are made from it.
4. The path is recorded, and only then are the positions forgotten.

The outline is worked out at once, since it is also part of the backup copy made later in the same mission. The areas take
longer and come back outside the event loop, so the picture is renewed a second time.

**Code:** `_handle_mission_end`, `_feed_learning_stores` in [`image.py`](../../custom_components/roomba_plus/image.py).

### A restart does not lose the running mission

Its positions are saved when the robot gets stuck and after each contact with the dock. After a restart the
first message decides:

| The robot reports … | |
|---|---|
| the same start time of the mission | it goes on, whatever the phase is: a short `charge` between rooms is no end |
| another one, or none | it is ended once, as if it had just stopped, and taken into the grid |
| a mission whose path is already recorded | the saved copy goes |

It is saved one step after the message that caused it. That message can also end the mission and delete the copy.

**Seen on:** 980: one mission stored twice and counted twice in the grid.

**Code:** `_consume_pending_checkpoint`, `_async_save_mission_checkpoint` in [`image.py`](../../custom_components/roomba_plus/image.py).

### It is learned even with the picture switched off

The learning is part of the entity of the cleaning map, and Home Assistant does not load one that is switched off. So
the setup then starts the learning alone, without an entity.

**Code:** `async_learn_without_entity` in [`image.py`](../../custom_components/roomba_plus/image.py).

## The areas

### Three missions come first

The floor is divided at its narrow places, and a doorway the robot has not crossed yet looks like a wall. So
no areas are made until the grid has learned from three missions since it was last empty. Three is a
compromise: later would be more reliable, and longer without any room.

**Tried before:** counting the missions the robot ever ran. After the grid was emptied, that number was in the
hundreds, and the areas were cut from the first mission.

**Seen on:** 980: 7 areas after one mission, 6 after four, 5 in the end.

**Code:** `maybe_recompute`, `MIN_MISSIONS_BEFORE_SEGMENTING` in [`room_seg_store.py`](../../custom_components/roomba_plus/room_seg_store.py).

### The areas follow the grid, up and down

They are worked out anew when the number of cells has changed by 30 either way, or when 30 cells belong to no
area. The work takes up to 1.5 seconds and runs outside the event loop, with a copy of the cells.

**Tried before:** only when the grid had grown. It shrank, and the areas stood for weeks over floor it no longer
had: 5,817 cells over a grid of 3,056.

**Seen on:** 980.

**Code:** `_grid_changed`, `async_maybe_recompute` in [`room_seg_store.py`](../../custom_components/roomba_plus/room_seg_store.py).

### An area is recognised by its cells

The number and the name of an area stay when a new one shares at least 30 % of the cells of both together. What
is left over is settled like this:

| An old area that nothing matches | |
|---|---|
| 80 % of its cells now lie in other areas | goes |
| some of its cells lie in another area | loses them: no floor is drawn twice |
| has no name and is not hidden | goes; it comes back if its floor does |
| has a name or is hidden | stays with what is left, since only the user may remove it |

An area is given its cells from the whole grid each time. So one that is not found again was not missed, it was
divided differently, and *all* new areas count for the 80 %, not only those that matched an old one.

**Tried before:** keeping every old area. One 980 had a third more cells in its areas than in its grid.

**Seen on:** three 980.

**Code:** `_match_rooms`, `_settle_unmatched`, `STALE_ABSORPTION_RATIO` in [`room_seg_store.py`](../../custom_components/roomba_plus/room_seg_store.py).

### A name is never lost to the arithmetic

When a named area is taken in by others, its name goes to the one that got most of it, unless that has a name.
When one area takes in at least half of each of two rooms with different names, it is divided between them
again. Several areas with one name are one room, by the user's choice, and are left alone.

That an area is hidden does not move on: hiding a real room is worse than showing a wrong one.

**Seen on:** 980: a mission carried back to the dock smeared the grid, and the hall took in the next room.

**Code:** `_carry_name_on_absorption`, `_keep_named_apart` in [`room_seg_store.py`](../../custom_components/roomba_plus/room_seg_store.py).

## The doors

### A door is where a path went through

Two areas that touch need not have a door. The robot cleans up to a wall from both sides, and the cells it
marks meet across it. So a door counts only when a mission's path led from three cells deep in one area to three
cells deep in the other. As long as no path was checked, all doors count.

**Seen on:** 980: four of ten doors were walls. No mission had crossed any of the four, and each of the others
had been crossed.

**Code:** `note_paths`, `driven_doors` in [`room_seg_store.py`](../../custom_components/roomba_plus/room_seg_store.py).

### Two rooms can have more than one door

A crossing within 80 cm of a known door belongs to it, else it is a second door of the same two rooms. The same
door was measured up to 77 cm apart, and two real openings lay 1.96 m and more apart. The place of a door is the
median of its last 20 measurements.

A door that is not found again stays as long as both areas are there and still meet at that place: a narrow
passage can drop out of the grid for a while.

**Code:** `_match_doors`, `_door_at_boundary` in [`room_seg_store.py`](../../custom_components/roomba_plus/room_seg_store.py).

### An opening is wider than the grid says

The grid is where the robot was, so an opening is narrower there than in the home. `width_mm` adds the robot's
radius on both sides to the narrowest point. `opening_mm` is the widest point without that; it and `constriction`
are for the diagnostics only, until they were seen in more homes.

The narrowest point is taken from the smoothed distances. In the raw ones nearly every boundary has a place one
cell from the edge, and all doors come out the same.

**Seen on:** 980: without the radius the openings came out 11 to 34 cm wide, narrower than the robot.

**Code:** `find_doors` in [`room_segmentation.py`](../../custom_components/roomba_plus/room_segmentation.py).

## The rooms map

### Walls are straight where the robot's lanes are

A 900-series cleans in lanes along the walls. If at least a quarter of its way runs within 2 degrees of the two
axes of its dock, the walls are taken to run along them too. By chance it would be 18 %. Without that no layout
is drawn, only the areas.

A step of up to 1.5 m counts for the direction: a robot that reports its position only every 4 to 6 seconds
covers that much on a straight lane.

**Seen on:** 980: 42 % of its way. Another 980, #290: with a limit of 45 cm the straight lanes were left out, and
the layout was never drawn.

**Code:** `axis_share`, `build_layout` in [`room_layout.py`](../../custom_components/roomba_plus/room_layout.py).

### A room is a rectangle less what other rooms drove

Each room gets the rectangle around the floor driven in it. Then, in this order:

1. The outermost 0.3 % of its cells do not count: a stray cell must not move a wall.
2. Two sides that face each other a wall's thickness apart meet halfway, in one wall.
3. Two rectangles that overlap in a strip of up to four cells share a ragged edge. The wall goes where it cuts
   off the fewest cells.
4. Of what still overlaps, the more rectangular room comes first. It takes nothing from a room that would
   lose more than a quarter, so a hall around a staircase keeps its shape.

Floor inside a room that nobody drove is furniture. A door is a gap across the direction the robot went, as wide
as the setting says, or as measured where that is at least 30 cm more.

**Code:** `_rectangle`, `_meet_halfway`, `_straighten_seams`, `_place` in [`room_layout.py`](../../custom_components/roomba_plus/room_layout.py).

### A Smart Map's walls are the edges nobody shares

**Applies to:** Smart Map robots.

iRobot's map gives each room as an outline, but no walls and no doors. Where two outlines touch, iRobot has
divided an opening: that is a door, or a wide passage. Every other edge is a wall, and two of them facing each
other a wall's thickness apart are one.

**Code:** `polygon_walls` in [`room_layout.py`](../../custom_components/roomba_plus/room_layout.py).

---

[Development](README.md) · [Rooms](rooms.md) · [Room commands](room-commands.md) · [Documentation home](../README.md)
