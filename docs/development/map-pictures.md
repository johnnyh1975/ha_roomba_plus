[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Map pictures

# Map pictures

How the maps are drawn, what lies over what, and when a picture is made anew.

**Applies to:** all robots with a map. Each rule says which.

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| know why a map looked mirrored or turned | [The view](#the-view) |
| know how the way and the cleaned floor are drawn | [The way](#the-way) |
| know what the Classic maps are drawn from | [What a Classic map is made of](#what-a-classic-map-is-made-of) |
| know where the rooms, walls and names of a Prime map come from | [What a Prime map is made of](#what-a-prime-map-is-made-of) |
| know when a picture is made anew, and when the cloud is asked | [When a picture is new](#when-a-picture-is-new) |

Where positions come from is on the page [Positions](positions.md), how the rooms of a 900-series are found on the
page [Maps](maps.md).

## The pictures

| Picture | Classic | Prime |
|---|---|---|
| Cleaning map: the way of this mission | `RoombaMapImage` in [`image.py`](../../custom_components/roomba_plus/image.py), drawn by [`map_renderer.py`](../../custom_components/roomba_plus/map_renderer.py) | `PrimeRoomsImage` with `include_live` in [`image_prime.py`](../../custom_components/roomba_plus/image_prime.py) |
| Rooms map: rooms, walls, doors | `RoombaRoomsImage` in [`image.py`](../../custom_components/roomba_plus/image.py) | `PrimeRoomsImage` in [`image_prime.py`](../../custom_components/roomba_plus/image_prime.py) |
| Floor plan of each map | `RoombaFloorPlanImage` in [`image.py`](../../custom_components/roomba_plus/image.py) | `PrimeFloorPlanImage` in [`image_prime.py`](../../custom_components/roomba_plus/image_prime.py) |
| iRobot's own picture | | `PrimeMapImage` in [`image_prime.py`](../../custom_components/roomba_plus/image_prime.py) |

What both generations share is in [`image_common.py`](../../custom_components/roomba_plus/image_common.py).

## Before you change something

| To change … | Function | Tests |
|---|---|---|
| which way round a map is | `map_mm_to_view`, `turn_view` in [`map_renderer.py`](../../custom_components/roomba_plus/map_renderer.py) | `TestTheClassicViewIsNotAMirrorImage`, `TestTheMapTurnsAsTheUserChose` in [`test_map_renderer.py`](../../tests/test_map_renderer.py) |
| what counts as a jump | `_allowed_step_mm` in [`map_renderer.py`](../../custom_components/roomba_plus/map_renderer.py) | `TestSelfCalibratingThreshold`, `TestDiscontinuityMarking` in [`test_map_renderer.py`](../../tests/test_map_renderer.py) |
| the zoom | `_compute_fit` in [`map_renderer.py`](../../custom_components/roomba_plus/map_renderer.py) | `TestBothImagesShareOneFrame`, `TestReplaceRangeAutoFitInteraction` in [`test_map_renderer.py`](../../tests/test_map_renderer.py) |
| which rooms the Classic rooms map draws | `_layout_source` in [`image.py`](../../custom_components/roomba_plus/image.py) | `TestTheRoomsMapOfA900WithoutCloud`, `TestTheRoomsMapDrawsWallsAndDoors` in [`test_image.py`](../../tests/test_image.py) |
| the picture of a robot without positions | `_async_cloud_coverage_png` in [`image.py`](../../custom_components/roomba_plus/image.py) | `TestCloudCoverageFeatureGate`, `TestARobotThatPromisesPoseAndNeverSendsOne` in [`test_image.py`](../../tests/test_image.py) |
| how answers to a request are turned | `_target_live_turn`, `_sync_live_turn` in [`image.py`](../../custom_components/roomba_plus/image.py) | `TestTheTurnFollowsTheSetting`, `TestAutomaticLearnsTheTurnFromThePath` in [`test_image.py`](../../tests/test_image.py) |
| the font of a name | `label_font` in [`map_renderer.py`](../../custom_components/roomba_plus/map_renderer.py) | `TestLabelsInScriptsDejaVuLacks` in [`test_map_renderer.py`](../../tests/test_map_renderer.py) |
| the numbers in the naming form | `render_area_map` in [`map_renderer.py`](../../custom_components/roomba_plus/map_renderer.py) | `TestNamingAreaMap` in [`test_map_renderer.py`](../../tests/test_map_renderer.py) |
| the names of Prime rooms and zones | `_async_note_map_names` in [`prime_room_map.py`](../../custom_components/roomba_plus/prime_room_map.py) | `TestTwoMapsWithTheSameNumbers`, `TestARoomTheMapHasLost` in [`test_prime_room_map.py`](../../tests/test_prime_room_map.py) |
| when a Prime map is read again | `_async_refresh_if_map_changed_locked` in [`image_prime.py`](../../custom_components/roomba_plus/image_prime.py) | `TestTheRoomMapIsRefreshedOnlyWhenItChanges`, `TestTheVersionCheckWatchesTheMapOnScreen` in [`test_prime_room_map.py`](../../tests/test_prime_room_map.py) |
| where robot, dock and zones are drawn | `_render_png` in [`image_prime.py`](../../custom_components/roomba_plus/image_prime.py) | `TestTheRobotIsDrawnOnlyOnItsOwnMap`, `TestTheDockIsDrawnWhereItWasSeen` in [`test_prime_room_map.py`](../../tests/test_prime_room_map.py), `TestLiveZonesBelongToTheirMap` in [`test_image_prime.py`](../../tests/test_image_prime.py) |

## The view

### The stored coordinates are a mirror image

**Applies to:** Classic.

Roomba+ stores positions with the robot's two axes swapped. A swap is a reflection, so everything drawn from it
straight would be flipped left to right. It is mirrored back in one place only, where millimetres become a picture.
What is stored keeps its coordinates, and the points a card uses for its overlay go the same way as the picture.

Prime maps come the right way round and are not mirrored.

**Seen on:** two 980, compared with their floor plans.

**Code:** `map_mm_to_view` in [`map_renderer.py`](../../custom_components/roomba_plus/map_renderer.py).

### A map has no north

Up is where the robot looked when it left its dock. So it depends on how the dock stands in the room, and is no fault:
the user can turn the picture by quarters. The turn comes after the mirror and is not stored in any position.

**Code:** `turn_view` in [`map_renderer.py`](../../custom_components/roomba_plus/map_renderer.py).

### Two pictures can share one zoom

Each picture zooms to what it shows. The rooms map then shows all rooms and the cleaning map only the part one
mission covered. Both give a card correct points, but for two different pictures, so one cannot lie over the other. A
shared extent (`_fit_bounds_px`) puts them on one.

The zoom also counts the outlines of the rooms, which lie outside the floor that was driven. Without them they
were cut off. And the robot takes up at most a quarter of the picture, however short its way.

**Code:** `_compute_fit` in [`map_renderer.py`](../../custom_components/roomba_plus/map_renderer.py).

## The way

**Applies to:** Classic.

### A jump leaves a gap in the line

The position after a jump is kept, only the line and the cleaned floor stop there
([why](positions.md#a-jump-starts-a-new-part)). A wrong gap costs a piece of line. A line across the home
would show a way the robot never took.

**Code:** `add_pose`, `_draw_path`, `_draw_cleaned_area` in [`map_renderer.py`](../../custom_components/roomba_plus/map_renderer.py).

### What counts as a jump is measured from the robot

A step is too long when the robot could not have driven it in the time. Its speed is the 90th percentile of its
last 40 steps, the time at least the median between its last 20 messages. A few jumps move neither, so they cannot
raise the limit that is to find them. An average would rise with them.

Neither goes below a fixed value (350 mm/s, 2.5 s): messages that arrive together would else make every
step a jump. Above 3 m a step is always one.

**Tried before:** a fixed 500 mm. A 980 sends a position every 1.8 seconds and drives up to 542 mm in that time.

**Code:** `_allowed_step_mm`, `_observed_speed_mm_s`, `_typical_dt_s` in [`map_renderer.py`](../../custom_components/roomba_plus/map_renderer.py).

### Floor is to scale, markers are not

The circles of cleaned floor have the size of the robot, since they say what was cleaned. Dock, robot and
line are marks like pins on a map: smaller than the real thing, but growing with the zoom.

**Tried before:** all marks in fixed pixels, so that the line was up to 17 times thinner than the floor beside it. Then
dock and robot in real size, which filled the picture of a robot that was stuck in one spot.

**Code:** `_mm_radius_px` in [`map_renderer.py`](../../custom_components/roomba_plus/map_renderer.py).

## Names and colours

### The background is transparent

A dark square looks wrong on a light dashboard. So the rooms maps have no background, and what is drawn must be
readable on light and dark: walls in a middle grey, light names with a dark edge.

**Code:** `ROOMS_MAP_CANVAS` in [`image_common.py`](../../custom_components/roomba_plus/image_common.py).

### Names are off until asked for

A map card draws the names itself, from the attribute `rooms`, and would show them twice. With a plain picture card there
are no names unless they are in the picture, so there is an option. It holds for all maps, zones included.

A room or zone without a name shows its number. The notice that asks for names goes by number, and the map is where
the user can see which one it is.

**Code:** `draw_room_layout_png` in [`image_common.py`](../../custom_components/roomba_plus/image_common.py), `_draw_labels` in [`image_prime.py`](../../custom_components/roomba_plus/image_prime.py).

### A font is chosen for each name

The bundled font, DejaVu Sans, has no Chinese, Japanese or Korean characters, and draws a box for each. Another bundled
font would add 5 to 20 MB. So a name is drawn with the first font that has all its characters: the bundled one,
those in `<config>/roomba_plus/fonts/`, which an update keeps, then those of the system.

**Seen on:** Combo j9+ with Japanese room names.

**Code:** `label_font`, `find_fallback_fonts` in [`map_renderer.py`](../../custom_components/roomba_plus/map_renderer.py).

## What a Classic map is made of

**Applies to:** Classic.

### The way comes from the robot, else from the cloud

| The robot … | Cleaning map |
|---|---|
| sends its position | its way, over the rooms where they can be laid over it |
| answers when asked | the way from the answers, over the rooms of the iRobot map |
| does neither | the floor cleaned in the newest mission, from the cloud |

What counts is whether a position has arrived, not whether the robot says it can. An i7 with lewis firmware says so
and never sends one, and its map stayed blank.

The picture from the cloud has its own scale. So nothing is drawn over it, and a card gets no points for it.
A path from answers gets none either. Its `position_source` says why.

**Code:** `async_image`, `_async_cloud_coverage_png` in [`image.py`](../../custom_components/roomba_plus/image.py).

### Answers are drawn in the map's coordinates

Answers to a request are in the iRobot map's coordinates, turned as in the app
([why](positions.md#nothing-of-it-is-stored)). They are turned back and handed to the renderer mirrored, as it mirrors
everything it draws. A path keeps the turn it was drawn with, also in storage. So when the setting changes, the
path on the screen turns with it, and the user can see at once whether it fits the rooms.

A turn read from the map holds for the whole mission. If the path shows that another one fits the rooms better, "Automatic" changes to
it and the path so far is turned.

**Code:** `_handle_live_position`, `_target_live_turn`, `_sync_live_turn` in [`image.py`](../../custom_components/roomba_plus/image.py).

### The rooms map takes the best rooms there are

| In this order | Coordinates |
|---|---|
| the iRobot map, when it is laid over the robot's coordinates | the robot's |
| the 900-series' own rooms, with straight walls | the robot's |
| the iRobot map as it is | its own; `alignment_pending` is on |

In the last case the rooms are right, but zones, doors and furniture are left out: they would be in the wrong place.
The attributes give millimetres in the coordinates of the picture, and `calibration_points` says how they become
pixels. They always belong to the picture drawn last.

A room has the name the account gives it, read where the room list reads it: the map's own outlines can come without one.

Doors come from the robot's own missions. When its position is corrected later, they are not moved, so a marker can
lie a little off.

**Code:** `_layout_source`, `_map_attributes`, `_local_attributes` in [`image.py`](../../custom_components/roomba_plus/image.py).

### The rooms are drawn again only when something changed

The outline of the rooms changes with the map's version, the alignment, the turn, a name or a drawing option. These
are the key of the kept picture. A room laid over the robot's coordinates more exactly later is not noticed until the
next version.

A 900-series' own rooms are worked out outside the event loop and kept for the attributes. A new position is written at most
every 2 seconds: the attributes hold the whole map.

**Code:** `_render_rooms_png`, `_refresh_local_attributes`, `_robot_moved` in [`image.py`](../../custom_components/roomba_plus/image.py).

## What a Prime map is made of

**Applies to:** Prime.

Everything comes in the map's own coordinates, in metres, and is drawn in millimetres. Nothing has to be matched as for
a Classic Smart Map.

### No file of the map is certain

iRobot decides for each map which files its bundle has: one account had five, another eight. A missing one means
only that this layer is not drawn.

| What | First from | Else from |
|---|---|---|
| Outline of a room | the map's metadata | `rooms` in the bundle: some robots have it only there |
| Name of a room | `rooms` in the bundle, as in the app | the metadata, then the last command, then its number |
| Name of a zone | `cleanZones` in the bundle | the last command, then its number |
| Walls | `floorPlan` in the bundle | where two rooms meet |
| Dock | where the robot was seen charging | `dockPose` in the bundle, from when the map was made |

**Seen on:** G185020, N185240 and Max 705 without outlines in the metadata; N185240 with four rooms and three names there.

**Code:** `async_build_prime_room_polygons`, `async_build_prime_floor_plan` in [`prime_room_map.py`](../../custom_components/roomba_plus/prime_room_map.py).

### Names belong to a map

Two maps can use the same number for two rooms. So names are kept for each map, and a deleted map takes its names with
it: a home mapped again counts from the start, and the old kitchen would name the new bedroom. A room that the
map no longer has goes from the lists.

Names are kept over a restart. Reading them is a cloud call that can fail, and what is set up before it would show
numbers.

**Seen on:** #300, #321.

**Code:** `_async_note_map_names`, `regions_gone_from_map` in [`prime_room_map.py`](../../custom_components/roomba_plus/prime_room_map.py).

### Outlines lie over the floor, not on it

Only rooms and cleaned floor are filled. Carpets, zones, furniture and borders are drawn as outlines: filled, they would
hide the rooms below. That holds for `borders` too, which are areas and not lines.

The marks of dock and robot differ in shape, have a white edge and are large enough for a small card.

**Tried before:** a robot in nearly the blue of its own way, 14 pixels wide. Two users reported it as missing.

**Code:** `_render_png`, `_draw_robot`, `_draw_dock` in [`image_prime.py`](../../custom_components/roomba_plus/image_prime.py).

### The robot is drawn only on its own map

The user can choose another map than the one the robot drives on. Its position, its way and the zones of the running mission
belong to the map it drives on, and are left out on another one. If the map is not known, they are drawn: most
homes have one map.

**Code:** `_live_position_belongs_here`, `_live_bundle_matches_plan` in [`image_prime.py`](../../custom_components/roomba_plus/image_prime.py).

## When a picture is new

**Applies to:** Prime.

### The map's version decides, not the robot's messages

Rooms are read from the cloud when the version of the map on the screen has changed, or its id. That is looked up when
the picture is asked for, in what the robot has already sent. Reading with every message would be a cloud call for each
percent of battery, and reading with every request one for as long as a dashboard is open.

The map on the screen is, in this order, the one the user chose, the one the robot reports, the first one. What is
compared and what is drawn must follow the same order.

A new version can be announced before its map is ready. If nothing could be drawn, the version does not count as seen,
the old picture stays, and it is tried again after a minute.

**Seen on:** #284: the version was read under a wrong name and was always empty, so every request asked the cloud.

**Code:** `_async_refresh_if_map_changed_locked`, `UNDRAWN_RETRY_S` in [`image_prime.py`](../../custom_components/roomba_plus/image_prime.py).

### The live map has two streams

| Stream | Brings | Counted as |
|---|---|---|
| positions | where the robot is, several in one message | `position_messages`, `position_points` |
| bundles, by a link to download | cleaned floor, ways, obstacles | `updates_received`, `decode_ok` |

Their numbers do not have to match. `trail_points_added` says how many positions were really taken. All counters start
anew when the integration is loaded.

`PrimeMapImage` listens to both and passes them on, so it cannot be switched off. It shows iRobot's own picture, which only comes
during a mission, and so the last one is kept over a restart. A mission brings about 26 of them, and only the last is
written, after a minute without a new one.

**Seen on:** one mission with 904 positions in 451 messages.

**Code:** `_async_watch_live_map`, `_feed_trail` in [`image_prime.py`](../../custom_components/roomba_plus/image_prime.py).

### A listener is closed, not just cancelled

Cancelling a task only asks it to stop. The stream must be closed and the end awaited, else iRobot's side keeps the old
subscription while a reload opens a new one. The same goes for a delayed write: it is done at the end, so it
cannot overwrite what the new instance has loaded.

**Seen on:** two robots whose live map and mission stream fell silent after a reload, until a restart. That this was the
whole cause is **assumed**.

**Code:** `async_will_remove_from_hass` in [`image_prime.py`](../../custom_components/roomba_plus/image_prime.py).

---

[Development](README.md) · [Maps](maps.md) · [Positions](positions.md) · [Documentation home](../README.md)
