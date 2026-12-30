[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Positions

# Positions

Where the robot is, how Roomba+ gets to know, and which positions it trusts.

**Applies to:** all robots that give a position. Each rule says which.

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| know which robot gives positions, and in which coordinates | [Three sources](#three-sources) |
| know what happens after a jump | [A jump starts a new part](#a-jump-starts-a-new-part) |
| know why a position does not reach the map | [What reaches the stored map](#what-reaches-the-stored-map) |
| know when a robot is asked, and when no longer | [Asking for a position](#asking-for-a-position) |
| know how the iRobot map and the robot's own coordinates meet | [The iRobot map](#the-irobot-map) |

What the positions become is on the page [Maps](maps.md), which room they mean on the page [Rooms](rooms.md).

## Three sources

| Source | Robots | Coordinates | Who corrects them | Used for |
|---|---|---|---|---|
| Sent by the robot (`_handle_pose` in [`image.py`](../../custom_components/roomba_plus/image.py)) | 900-series | from the dock, in cm | Roomba+, at the next contact with the dock | live picture, current room, stored map |
| Asked for ([`live_position.py`](../../custom_components/roomba_plus/live_position.py)) | Smart Map robots of the Classic generation | the iRobot map's, in m, turned as in the app | the robot | live picture, current room, tracker; nothing is stored |
| Live map stream ([`image_prime.py`](../../custom_components/roomba_plus/image_prime.py)) | Prime | the iRobot map's, in m | the robot | the path on the rooms map |

All three can lose their place for a while. The difference is who knows better. A 900-series has only its dock, so
Roomba+ corrects the way since the last contact with it. A Smart Map robot finds its map again by itself, and only
the time until then has to be bridged. So there is no common pipeline: only the step that is still plausible
(`MAX_PLAUSIBLE_STEP_MM`) and the marking of jumps are shared.

```mermaid
flowchart LR
    P["Position sent by<br/>a 900-series"] --> B["Jump?<br/>Mark it"]
    B --> V["Live picture"]
    B --> D["Contact with the dock:<br/>correct the last part"]
    D --> A["Match the earlier parts<br/>with known floor"]
    A --> G["Stored map"]
```

## Before you change something

| To change … | Function | Tests |
|---|---|---|
| where a mission is split | `split_into_segments` in [`trajectory_segments.py`](../../custom_components/roomba_plus/trajectory_segments.py) | `TestSeveralBreaksInOneMission` in [`test_trajectory_segments.py`](../../tests/test_trajectory_segments.py) |
| how a part finds its place | `anchor_segment` in [`segment_anchoring.py`](../../custom_components/roomba_plus/segment_anchoring.py) | `TestFindingTheOffset`, `TestRefusingRatherThanGuessing` in [`test_segment_anchoring.py`](../../tests/test_segment_anchoring.py) |
| what the stored map learns from | `_anchored_runs` in [`image.py`](../../custom_components/roomba_plus/image.py), `LearnedRun` in [`segment_anchoring.py`](../../custom_components/roomba_plus/segment_anchoring.py) | `TestAnchoringBeforeTheGrid` in [`test_image.py`](../../tests/test_image.py) |
| how the way is corrected at the dock | `_handle_dock_contact_confirmed`, `_interpolate_and_correct_segment` in [`image.py`](../../custom_components/roomba_plus/image.py) | `TestDockAnchorBuffering`, `TestPickupIsNotDrift`, `TestSeveralPickupsInOneMission`, `TestARobotCarriedBackIsNotDrift`, `TestTheDockContactMeasuresAtTheDock` in [`test_image.py`](../../tests/test_image.py) |
| when a robot is asked | `_evaluate` in [`live_position.py`](../../custom_components/roomba_plus/live_position.py) | `TestWhenItAsks` in [`test_live_position.py`](../../tests/test_live_position.py) |
| when asking stops | `_stalled`, `_give_up`, `_new_leg_after` in [`live_position.py`](../../custom_components/roomba_plus/live_position.py) | `TestWhenItGivesUp`, `TestARobotThatHasAnsweredStalls` in [`test_live_position.py`](../../tests/test_live_position.py) |
| which answers are dropped | `_on_the_map` in [`live_position.py`](../../custom_components/roomba_plus/live_position.py) | `TestAnswersFromTheRobotsOwnFrame` in [`test_live_position.py`](../../tests/test_live_position.py), with two recorded missions |
| how the iRobot map is laid over the robot's coordinates | `align` in [`umf_aligner.py`](../../custom_components/roomba_plus/umf_aligner.py) | `TestAlign`, `TestU1ValidateTransform` in [`test_umf_aligner.py`](../../tests/test_umf_aligner.py) |

## What reaches the stored map

**Applies to:** 900-series.

### A jump starts a new part

A robot that is carried, or finds its place again, continues in coordinates whose relation to those before is
unknown. Distances and lines are right within a part and mean nothing across a jump. A mission can have several.

The position after a jump is kept and marked, never dropped.

**Tried before:** dropping it. The next position was then compared with the one before the jump, was too far away as
well, and so were all that followed.

**Code:** `split_into_segments` in [`trajectory_segments.py`](../../custom_components/roomba_plus/trajectory_segments.py), `add_pose` in [`map_renderer.py`](../../custom_components/roomba_plus/map_renderer.py).

### The dock proves only the last part

At the dock the true position is known, so the part that ends there can be corrected. The parts before a jump are not
proven by it. Each is matched against floor that is already known: its pattern is turned and moved until most
of it lies on that floor. It gets the place it fits best, turned and moved, or none:

| No place is taken when | |
|---|---|
| fewer than 40 cells lie on known floor | two small patches always overlap somewhere |
| another place fits nearly as well (less than 1.25 times worse) | it would be a coin toss |

A part without a place stays in the live picture and out of the stored map. The next mission covers that floor again,
while a part in the wrong place would spoil the map for many missions.

The search goes 3 m each way and in steps of 15 degrees. A robot is mostly set down near where it was picked up, and
a wider search finds more wrong places.

**Code:** `anchor_segment` in [`segment_anchoring.py`](../../custom_components/roomba_plus/segment_anchoring.py), `_anchored_runs` in [`image.py`](../../custom_components/roomba_plus/image.py).

### Drift grows, a lift happens at once

The last position at the dock should be the dock. What it is off by is corrected in the way since the last contact.
How, depends on the reason:

| The robot … | Correction |
|---|---|
| drove by itself | nothing at the start, all of it at the end, evenly in between: drift grows on the way |
| was lifted (`bbrun.nPicks` rose during the mission) | the same for every position since the last jump; those before stay |
| was not lifted, but is off by more than 1.5 m | none: that is no drift. The part stays in the live picture and out of the stored map |

The turn is corrected as well once the robot's heading in the dock is known: from at least five dockings that
agree within 5 degrees. A docking after the robot was stuck does not count for it. The start of a mission does.

**Seen on:** 980: drift of 0.2 and 0.5 m; and once 6.2 m, where the robot was carried back without counting it.

**Code:** `_compute_dock_correction`, `_interpolate_and_correct_segment`, `_carried_back` in [`image.py`](../../custom_components/roomba_plus/image.py).

### After being stuck, positions wait for the dock

A stuck robot is often freed by hand, and set down a little differently. What it reports then fits together, but no
longer fits what came before. Nothing in its messages tells that apart from a robot that freed itself. So the
positions after a stuck event are held back until the next contact with the dock, corrected there, and only then
added. If the mission ends without one, they are left out. The live picture shows them all along.

**Code:** `on_message`, `_handle_pose` in [`image.py`](../../custom_components/roomba_plus/image.py).

### The contact is measured at the dock

A contact counts after two messages at least 2 seconds apart: between two rooms some robots report `charge`
for 21 ms. It is then measured against a position sent *at* the dock, or within 50 cm of it. If there is none
yet, Roomba+ waits up to 5 minutes, and a mission that ended meanwhile waits too. Without one nothing is
corrected.

**Tried before:** the last position known. A 980 sends none on its way home, so its last one was 3.0 and 7.6 m away,
and most of a mission was taken for a robot that had been carried. At the dock it was 0.17 and 0.10 m off.

**Code:** `_wait_for_dock_pose`, `_settle_dock_contact_at_end` in [`image.py`](../../custom_components/roomba_plus/image.py).

### A mission that began elsewhere is not learned

Positions are counted from where a mission starts. One that starts away from the dock is turned and moved against all
others, so it is shown live but does not reach the stored map. The phase before the start tells: `charge` means
the dock, anything else does not. When nothing was seen before, the dock is assumed.

**Seen on:** 980: a mission turned by 95 degrees; 23 % of its floor lay outside the home and made two areas that stayed.

**Code:** `_mission_start_on_dock`, `_handle_mission_end` in [`image.py`](../../custom_components/roomba_plus/image.py).

### The robot's axes are swapped, once

The robot's x is Roomba+'s y, and it counts in centimetres. Both are changed where a position comes in, and nowhere else,
so everything stored is in millimetres and in the same coordinates.

**Code:** `pose_point_to_map_mm` in [`geometry_utils.py`](../../custom_components/roomba_plus/geometry_utils.py), `_handle_pose` in [`image.py`](../../custom_components/roomba_plus/image.py).

## Asking for a position

**Applies to:** Smart Map robots of the Classic generation.

These robots do not send a position, but many answer when asked, once a second over the local connection. Roomba+ asks
only while the robot drives in a mission. It never asks a robot that sends its position by itself.

| Robot | Asked |
|---|---|
| i7+, lewis firmware | answers: 100 of 100 requests at twice the speed |
| j9+, topaz firmware | answers, with pauses |
| i3, daredevil firmware | 2,875 requests in 51 minutes, no answer |
| Braava jet m6 | answers without a position for a whole mission |

### Nothing of it is stored

The answers draw the live picture, name the current room and feed the tracker. The stored map of these robots comes from
the cloud's record of each mission. A wrong angle in the picture is gone with the next mission, one in the stored
map is not.

The angle was wrong before: the answers are in the iRobot map's coordinates, as the app has turned that map, and
not in the dock's. That turn is taken back, and a setting can correct it.

**Seen on:** two i-series with lewis firmware, whose path lay a quarter turn beside the rooms.

**Code:** `requested_position_mm` in [`live_position.py`](../../custom_components/roomba_plus/live_position.py), `_handle_live_position` in [`image.py`](../../custom_components/roomba_plus/image.py).

### A robot that has answered once is asked again

Three requests without an answer mean two different things. A robot that never answered cannot do it, and is left alone
until the next mission. One that has answered is only silent for now, and is asked again after 30, then 60, then
every 120 seconds, up to ten times. The same holds for a robot that answers for two minutes without knowing its place.

A stop of five minutes or more, such as a recharge, starts the count anew. The short `charge` phases between rooms do
not.

roombapy keeps "does not answer" for the whole connection and then refuses without asking. So Roomba+ clears that
before each try.

**Seen on:** i7+: three requests answered together, 61 to 69 seconds late. j7+: no position in the first two minutes
of a zone mission. j9+, #283: ten pauses, a recharge of an hour and a half, then answers again.

**Code:** `_stalled`, `_new_leg_after`, `_forget_library_verdict` in [`live_position.py`](../../custom_components/roomba_plus/live_position.py).

### After a stop a robot can be lost for half a minute

A j9+ that had refilled its tank answered in coordinates that began where it stood. So it seemed to be at the origin
of the map, in the kitchen, while it was at its dock 6.5 m away. After 30 to 40 seconds it found its map, and the
answers jumped back. Its map id did not change, so that does not tell.

An answer is held back when it lies within 1 m of the origin and came there by a jump. If the next jump leads
away again, the held answers are dropped. After two minutes without one they were real, and are handed on.

**Seen on:** Combo j9+, topaz firmware, #271; both recorded missions are in [`test_live_position.py`](../../tests/test_live_position.py).

**Code:** `_on_the_map` in [`live_position.py`](../../custom_components/roomba_plus/live_position.py).

## The iRobot map

**Applies to:** Smart Map robots of the Classic generation.

### Doors lay the map over the robot's coordinates

iRobot's map and a position counted from the dock are two sets of coordinates. The doors are in both: in the map as
gaps between two wall points about as wide as a door, for the robot as places it went through. Two matching pairs
give the turn and the move. The result is used when the doors then lie at most 15 cm apart on average (a confidence
of 70 %).

Two doors are a pair when they lie within 40 cm of each other *before* anything is turned. So a match is only found
where the two sets nearly agree already, and larger differences end without one.

A robot that sends no position has no doors of its own. For it the places where it changed rooms, from the cloud's
records, stand in for them.

Without a match the map is still drawn, in its own coordinates, and room sizes are right. Only what needs both,
such as marking a stuck place on the rooms map, is left out.

**Tried before:** checking the result with the middles of the rooms. They are far from every door, so every match
looked bad.

**Code:** `align`, `_validate_transform` in [`umf_aligner.py`](../../custom_components/roomba_plus/umf_aligner.py), `async_align` in [`cloud_refresh.py`](../../custom_components/roomba_plus/cloud_refresh.py).

### A new map version needs its outlines

The map that is laid over must be built from the map's own regions, which carry the outlines. The list of rooms has
names only and is used when there is nothing else.

**Tried before:** the list of rooms, after each new version. The rooms map stayed empty until a restart.

**Code:** `aligner_from_umf` in [`umf_aligner.py`](../../custom_components/roomba_plus/umf_aligner.py).

---

[Development](README.md) · [Maps](maps.md) · [Rooms](rooms.md) · [Documentation home](../README.md)
