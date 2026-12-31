[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › The vacuum

# The vacuum and what all entities share

What the vacuum entity shows and sends, and what every entity of a robot gets from its base class.

**Applies to:** Classic and Prime robots, unless a rule says otherwise.

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| know why the vacuum shows a state | [The state](#the-state) |
| know why an attribute is old or empty | [The attributes](#the-attributes) |
| know what a button on the vacuum card sends | [The commands](#the-commands) |
| write a new entity | [What every entity has](#what-every-entity-has) |

What starts with rooms is in [Room commands](room-commands.md), what an action checks in [Actions](actions.md).

## Before you change something

| To change … | Where | Tests |
|---|---|---|
| the state | `activity` in [`vacuum.py`](../../custom_components/roomba_plus/vacuum.py), `PHASE_TO_ACTIVITY` in [`const.py`](../../custom_components/roomba_plus/const.py) | `TestVacuumActivityMapping`, `TestPrimeActivityPrefersCleanMissionStatusPhase`, `TestAPrimeRobotToppingUpIsNotDocked` in [`test_vacuum.py`](../../tests/test_vacuum.py) |
| an attribute | `extra_state_attributes` in [`vacuum.py`](../../custom_components/roomba_plus/vacuum.py) | `TestVacuumAttributes`, `TestStaleRoomsDoNotSurviveIntoANewMission` in [`test_vacuum.py`](../../tests/test_vacuum.py) |
| what a start carries | `_start_mode`, `_async_send_start` in [`vacuum.py`](../../custom_components/roomba_plus/vacuum.py) | `TestAPlainStartCarriesTheSelectedMode`, `TestPausedResume` in [`test_vacuum.py`](../../tests/test_vacuum.py) |
| skipping a room | `_classic_skip_command`, `_track_skip` in [`vacuum.py`](../../custom_components/roomba_plus/vacuum.py) | `TestSkipTheCurrentRoom`, `TestASkipKeepsThePlan` in [`test_vacuum.py`](../../tests/test_vacuum.py) |
| which entities become unavailable | `_live_state` of the class, [`availability.py`](../../custom_components/roomba_plus/availability.py) | `TestTheClassificationIsDeliberate`, `TestLiveEntitiesListenForTheSignal` in [`test_availability.py`](../../tests/test_availability.py) |
| the device page | `_prime_device_fields`, `_async_update_device_name` in [`entity.py`](../../custom_components/roomba_plus/entity.py) | `TestPrimeDeviceInfo`, `TestPrimeNeverRenamesItsOwnDevice` in [`test_entity.py`](../../tests/test_entity.py) |

## The state

### The cycle corrects the phase

The state comes from the [phase](classic-robots.md#phases). `cycle` says whether a mission is open, and it has the last
word:

| Phase says | `cycle` | The vacuum shows |
|---|---|---|
| docked or idle | open | paused: the robot charges in the middle of its mission, or waits |
| returning | none | docked (Prime): the mission is over, the robot stands in its dock |

A missing `cycle` counts as none on Classic, or a robot that has just connected would show as paused. On Prime it is
unknown, and corrects nothing.

**Seen on:** a Prime robot that charged during its mission showed cleaning, docked, cleaning, and automations for "docked" ran
in the middle of it. Another showed returning while it stood in its dock.

**Code:** `activity`, `_prime_cycle_is_idle` in [`vacuum.py`](../../custom_components/roomba_plus/vacuum.py).

### On Prime the phase comes before the timeline

The timeline has "travel" for the way to the next room and for the way home. Only the phase tells them apart. The timeline
is used when the phase is missing or unknown, and an event nobody knows is idle, not an error.

So the vacuum follows both coordinators, and writes its state with every message of either.

**Seen on:** a vacuum that followed the timeline alone. It stayed on "returning", because the last change was one of the phase.

**Code:** `activity`, `async_added_to_hass` in [`vacuum.py`](../../custom_components/roomba_plus/vacuum.py), `MISSION_EVENT_TYPE_TO_ACTIVITY` in [`const.py`](../../custom_components/roomba_plus/const.py).

### What has no state is an attribute

Home Assistant knows six states of a vacuum. "Washing the pad" and "mopping" are not among them, and an entity with a
state of its own would be broken. They are the attributes `dock_activity` and `cleaning_mode`, in words that do not change with
the language.

**Code:** `_prime_dock_activity`, `_prime_cleaning_mode` in [`vacuum.py`](../../custom_components/roomba_plus/vacuum.py).

## The attributes

### During a mission the command counts, after it the record

| Attribute | While the robot cleans | Between missions |
|---|---|---|
| `planned_room_order`, `mission_destination` | from the command: `cleanMissionStatus.cmd.regions`, else `lastCommand.regions` | from the last record |
| `last_cleaned_rooms`, `room_coverage` | from the last record | from the last record |

The record knows nothing of the running mission, so it must not overwrite the first row.

Room names need the map's names from the cloud. When these are missing for a moment, the last list that had names stays.
Not during a mission: a start of the whole home names no rooms, and the old list would look like this mission's.

**Seen on:** rooms that were gone and came back minutes later; a start of the whole home that showed the room of the day before.

**Code:** `extra_state_attributes` in [`vacuum.py`](../../custom_components/roomba_plus/vacuum.py).

### In the dock the position is zero

A 900 counts its way from the dock. Back in the dock it has drifted, by 3 and by 5 m on one robot, until the next mission starts at
zero again. So in the dock the position is the dock's, and only the heading is the robot's.

More on positions: [Positions](positions.md).

### An old error is not shown

The robot keeps its last error after the mission. The vacuum hides it by the same rule as the error sensor
(`MissionStatus.error_is_stale`).

## The commands

### A start takes the chosen mode along

| Robot | A start without rooms sends |
|---|---|
| paused | `resume`. On Prime a `start` would end the paused mission and begin a new one |
| can mop, Classic | the mode, 2, 4 or 6. The Classic app has no 512 |
| can mop, Prime | every room of the map, each with the mode. The list goes by position: one mode for the first room would leave the others to the robot |
| only vacuums, suction level picked (Prime) | every room, for the level |
| anything else, or the rooms are not known | the plain start, and the log says what was left out |

Whether a robot can mop is its own word (`cap.oMode` 4 or 256). Unknown keeps the plain start.

The fan speed on a Prime robot's card is the same choice as the suction select. It is kept for the next start and not written to
the robot: iRobot's app does not write it either, and a written level came back one step higher.

**Seen on:** a Combo set to mopping that vacuumed after a press on start; a robot that mopped one room and vacuumed
the rest.

**Code:** `_start_mode`, `_async_send_start`, `_prime_start_whole_home` in [`vacuum.py`](../../custom_components/roomba_plus/vacuum.py).

### While the dock works, a Prime robot takes no command

During a mission the dock empties the bin (302), refills the tank (403), washes (602) or dries the pad (702). iRobot's app then
shows no buttons. Roomba+ refuses start, stop, pause, resume and dock, and says what the dock is doing. Finding the robot always
works. For Classic this was never checked, so nothing is refused there.

**Code:** `_dock_operation_in_progress`, `_async_send_verb` in [`vacuum.py`](../../custom_components/roomba_plus/vacuum.py).

### Return to base has two meanings

A robot in its dock takes `dock` as "empty the bin". This is not prevented: the state may be wrong, and a robot that is not
called home is worse than a bin emptied once too often.

A Classic robot that cleans does not take `dock`. It is paused first, and stopped if it has not paused after ten seconds.
A Prime robot takes it at once.

**Seen on:** one `dock` to a full robot in its dock started 22 seconds of emptying; an i7+ still cleaned a minute after a `dock`.

**Code:** `async_return_to_base` in [`vacuum.py`](../../custom_components/roomba_plus/vacuum.py).

### Skipping needs the room

**Applies to:** Classic. A Prime robot takes the word `skip` alone.

The command names the mission's map and the one room to skip, as in iRobot's app. It is refused with a reason when the robot does not
offer it (`cap.mc` 2 or 3), is not cleaning, or the room is not known. The room is the one shown, or the one in `params`,
by its name in this mission. The active map can be another one.

In the last room there is nothing left to do, so the robot is sent home. But only when it is known to be in that room.

After a skip:

1. The room counts as done at once: nobody waits for it, and it is not a cleaned room.
2. Where the robot is now is shown by its position. If none has come after 20 seconds, the next planned room is taken, unless the last
   position is still in the skipped room. Then the robot did not obey.

The state before, after 20 seconds and after a minute is kept for the diagnostics.

**Tried before:** `skip` without a room. An s9+ noted it and cleaned on.

**Code:** `_classic_skip_command`, `_skip_room_index`, `_track_skip` in [`vacuum.py`](../../custom_components/roomba_plus/vacuum.py).

### Find is a command like the others

`find` makes a Prime robot chime. Two other ways exist in the app and did not work: the cloud's echo request, and
the field `echo` in `rw-constatus`.

## What every entity has

### Only what is true now becomes unavailable

A class with `_live_state = True` shows what the robot does or reports now: phase, battery, signal, position. When the robot
has been away for 60 seconds, these entities become unavailable. History, counters, settings and the last mission
stay, because they are still true.

The minute is for a short loss of Wi-Fi, after which roombapy connects again. The connection sensor shows it at
once.

| | Available means |
|---|---|
| Classic | the local connection stands |
| Prime | Roomba+ is connected to the cloud, and so is the robot (`rw-constatus`). The second alone is not enough: without our own connection the last "connected" stays for ever |

Nothing known counts as available. When the robot is back, every live entity is written again: many wait for a value of their own
that may not come for hours.

**Seen on:** a robot with an empty battery that showed "cleaning, 99 %" for three and a half hours.

**Code:** `available` in [`entity.py`](../../custom_components/roomba_plus/entity.py), `LocalAvailabilityWatcher`, `PrimeAvailabilityWatcher` in [`availability.py`](../../custom_components/roomba_plus/availability.py).

### An entity id is English

Home Assistant would make the id from the translated name, and it would differ from home to home. So
`suggested_object_id` gives the key at the end of the unique id. For this a class sets `_attr_translation_key` and
never `_attr_name`, and its unique id is the robot's id, `_`, and the English key.

The vacuum has no key: its unique id is the robot's.

**Code:** `suggested_object_id` in [`entity.py`](../../custom_components/roomba_plus/entity.py).

### The device's name has one source

Home Assistant reads the device information only when the device is made. A new name has to be written to the device registry, unless
the user has given one there.

On Classic the name is in the robot's state, which can still be incomplete when the entity is made. So it is written when the entity is
added. On Prime the name is the entry's title, and nothing is written.

The entity's own `device_entry` is asked first. The registry's functions for finding a device change between versions of Home
Assistant.

**Seen on:** a Prime device whose name changed between its own and "Roomba 6099" four times an hour, on 72 entities at once. It
threw every open dashboard out.

**Code:** `_async_update_device_name`, `_prime_device_fields` in [`entity.py`](../../custom_components/roomba_plus/entity.py).

### What Home Assistant owns is not set here

`last_seen_segments` is Home Assistant's own property and cannot be assigned. Home Assistant has it only since 2026.3, so
it is read with a default and never declared. Read plainly on an older version, it stops the whole cloud refresh there:
the entities after the vacuum are not told.

**Tried before:** declaring it. No vacuum could be set up any more.

### A change of the rooms must last

When the rooms differ from those the user has given areas, Home Assistant asks them to do it again. That is a lot to ask, so
the difference must be there in three readings of the cloud in a row. One reading with other ids has happened without a
new map.

**Code:** `_handle_coordinator_update` in [`vacuum.py`](../../custom_components/roomba_plus/vacuum.py).

---

[Development](README.md) · [Room commands](room-commands.md) · [Actions](actions.md) · [Classic robots](classic-robots.md) · [Prime robots](prime-robots.md) · [Documentation home](../README.md)
