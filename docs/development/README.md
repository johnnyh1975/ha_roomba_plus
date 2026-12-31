[Roomba+](../../README.md) › [Documentation](../README.md) › Development

# How Roomba+ works inside

For anyone changing the code. One page per topic, not per module: a rule often holds in several
modules, and it is explained once. [Architecture](../ARCHITECTURE.md) is the overview, and the pages
here go into detail.

| Page | Holds |
|---|---|
| [Missions](missions.md) | when a mission starts and ends, how it ended, what is stored, what the cloud adds |
| [Rooms](rooms.md) | which room the robot is in, which rooms count as cleaned, how long a room takes |
| [Room commands](room-commands.md) | which rooms are offered, what their ids mean, which map and version a command carries |
| [The vacuum](vacuum.md) | which state it shows, what its buttons send, and what every entity gets: availability, id, device |
| [Switches, selects and buttons](controls.md) | which settings and commands get an entity, what a select offers, when it can be used, how it follows the robot |
| [Sensors](sensors.md) | when a sensor exists, what it shows without a value, what makes it change |
| [The tracker](tracker.md) | what the device tracker shows, which area a room gets |
| [Schedules](schedules.md) | what a robot can store, whose a schedule is, how it is written, what the calendar and presence do with it |
| [Actions](actions.md) | what an action accepts, how a command the robot ignored is noticed, what a backup holds |
| [Positions](positions.md) | where the robot is, which positions are trusted, when a robot is asked for one |
| [Maps](maps.md) | the grid of a robot without a map, its areas, doors and walls |
| [Map pictures](map-pictures.md) | how maps are drawn, where the parts of a Prime map come from, when a picture is made anew |
| [Starts that wait](waiting-starts.md) | when a robot is ready for its next mission, how much battery it needs, the battery level between two reports |
| [Cleaning when it is dirty](demand-cleaning.md) | when a robot is started because of the dirt it found |
| [What a robot can do](capabilities.md) | who decides it, what happens when it changes |
| [Classic robots](classic-robots.md) | what their phases, numbers and fields mean, what they can do, whose error texts are shown |
| [Prime robots](prime-robots.md) | how their state is read and kept, what happens after an outage, what the cloud is asked for |
| [Maintenance](maintenance.md) | how long a part lasts, when a cleaning task is due, which part an id is |
| [Learned figures](figures.md) | what is learned about one robot, the battery's state, the two health scores |
| [The REST API](rest-api.md) | why the endpoints answer as they do, when the version goes up |
| [Diagnostics](diagnostics.md) | what a download holds, what is taken out of it, how to read it |
| [Data from the cloud](cloud-data.md) | when the cloud is asked for a Classic robot, which of its maps and versions count |
| [Notices and events](notices.md) | when a notice comes, when only an event, what the notices about contacts and furniture look at |
| [The iRobot account](account.md) | when a login is made, what a rejected one does, where a robot's local password comes from |
| [Dialogs](dialogs.md) | which way a robot takes into Home Assistant, what a new password changes, what an option needs |
| [Home Assistant](home-assistant.md) | how an entry is set up, reloaded and removed |
| [Errors](errors.md) | which errors are caught by name, what happens with one nobody expected |
| [Migrations](migrations.md) | what an update does with an existing entry and its entities |
| [Tests](tests.md) | what stands in for a robot and for the cloud in the tests, and what each can prove |

What iRobot's cloud and the Prime robots send is described in roombapy-prime, in
[docs/protocol](https://github.com/johnnyh1975/roombapy-prime/tree/main/docs/protocol). What users
see is explained in the [user documentation](../README.md).

## What goes where

| A reason that … | goes |
|---|---|
| concerns one place in the code | there, in a comment of three lines or a docstring of six at most |
| holds in several places, or needs more room | on the page of its topic, as a rule; the code points to it |
| is about what the cloud or a Prime robot sends | to roombapy-prime, `docs/protocol/` |
| tells how the code got here: versions, dates, who reported it | in the commit and the release notes |
| repeats what the code says | nowhere |

The code points to a rule by its page and heading:

```python
# Why: docs/development/missions.md#a-pause-between-rooms-is-not-the-end
```

`scripts/check_doc_pointers.py` reports a pointer whose page or heading does not exist. When you
rename a heading, change its pointers with it.

## How a page is built

1. **Applies to**: which robots, by generation and series.
2. **How it works**: the course of things today, with a diagram where it branches, and one real case from
   a recording.
3. **Before you change something**: a table from the intention to the function, its tests and a recording.
4. **Rules**: one heading per rule that says the rule, then the reason, what was tried before, what it was
   seen on, and where the code does it.

**Seen on** names the robot, its firmware where known, and the recording or the issue. A rule nobody
has seen confirmed says **Assumed**. Check a statement against the code or a recording before you move
it here: a wrong comment misleads one reader, a wrong page all of them.
