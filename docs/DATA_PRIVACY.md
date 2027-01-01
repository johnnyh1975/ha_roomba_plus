[Roomba+](../README.md) › [Documentation](README.md) › Data privacy & data flow

# Data privacy & data flow

What Roomba+ sends where, what it keeps on your disk, and what is in a
diagnostics download — verified against the current code rather than written
from memory. If anything here stops matching the code, that is a documentation
bug; please open an issue.

This covers **the whole stack**. Roomba+ uses a library called
`roombapy-prime` for V4/Prime robots, which you did not choose separately and
should not have to read the documentation of. Its own
[DATA_PRIVACY.md](https://github.com/johnnyh1975/roombapy-prime/blob/main/docs/DATA_PRIVACY.md)
covers the same ground for people writing code against it, and it names two
things as "a decision for whatever you build on top" — what gets written to
disk, and how often data is fetched. Roomba+ is that thing, and both are
answered below.

## Where your data goes

**Applies to:** all robots; a Classic robot without the iRobot account talks to the robot and reads iRobot's public parts and help pages, nothing else

**Only to iRobot's own infrastructure, and to your own Home Assistant.**
There is no analytics, telemetry, crash reporting, or intermediary server of
any kind, in either the integration or the library.

For V4/Prime robots:

- iRobot's login chain — your username and password go to iRobot's own
  identity provider and auth service, exactly as their app does
- AWS Cognito for temporary credentials, on **iRobot's** AWS account
- AWS IoT over MQTT for the live connection, and iRobot's REST API for maps,
  schedules, favorites and history

For Classic robots the local connection talks **only to the robot on your own
network**. Cloud features are optional and off unless you enter credentials.

For every robot, once per start of the integration, Roomba+ reads iRobot's
public parts and help pages for the robot's model
(`content-prod.iot.irobotapi.com`), for the guide and shop links on the
maintenance entries and the help link of an error. That request carries the
model number (SKU) and Home Assistant's language and country, no account,
no robot id and nothing else; it is made without an iRobot account too.

Nothing is sent to the maintainer, to this project, or anywhere else. A
diagnostics download goes wherever *you* send it — see below. The same list
in machine-readable form: [`disclosure.yaml`](../disclosure.yaml).

## What Roomba+ keeps on your disk

**Applies to:** all robots

The library writes nothing. Roomba+ does, and this is the list:

| Store | What is in it |
|---|---|
| `roomba_plus_missions` | mission history: times, durations, area, rooms cleaned |
| `roomba_plus_mission_archive` | the robot's mission history as iRobot's cloud keeps it (Classic with your iRobot login), read from `/missionhistory` |
| `roomba_plus_mission_timer` | the running mission's elapsed time |
| `roomba_plus_mission_flow` | the running mission, so a restart of Home Assistant during it carries it on (Classic): its start time, who started it, its rooms and scope, the battery at its start, the recharge so far, the robot's stuck and pick-up counters, any error code, whether it got stuck, its cleaning mode, whether it cleaned in its current room, and whether it was last heading home for its battery; cleared when the mission ends |
| `roomba_plus_maintenance` | when each part was last reset |
| `roomba_plus_robot_profile` | model, battery type, capacity |
| `roomba_plus_zones` | your zone names and aliases |
| `roomba_plus_roomseg` | room ids and names |
| `roomba_plus_cloud_maps` | the rooms, zones and maps of your iRobot account as last read (Classic with your iRobot login), with the time, so they are there when iRobot's cloud is not; removed when you take the account off the robot |
| `roomba_plus_geometry`, `_grid`, `_outline` | map geometry for rendering |
| `roomba_plus_trajectories` | where the robot drove, for the map trail |
| `roomba_plus_dirt_threshold` | learned per-room dirt levels |
| `roomba_plus_last_mission` | what the robot reported during its last cleaning, its path included ([what is in it](#what-is-in-a-mission-recording)); the next cleaning replaces it, and turning off *Record the last cleaning* deletes it |
| `roomba_plus_freeze` | which rooms are excluded from automatic cleaning |

These live in Home Assistant's own `.storage` directory, on your machine, and
are removed when you delete the config entry.

**Nothing here is uploaded anywhere.** The map trail in particular is a record
of your floor plan and when rooms were occupied enough to need cleaning — it
stays local, and you can turn the trail off in the options.

Credentials are held by Home Assistant's config entry storage, the same as
every other integration.

## How data is updated, and how often it talks to the cloud

**Applies to:** Classic and Prime, each in its own part

**Classic robots, local connection.** The robot pushes its state over the local
connection and Home Assistant updates the moment it reports; there is no
polling. If the connection drops, the entities that show the robot's live state
become unavailable until it reconnects, rather than showing old values as
current.

**Classic robots with an iRobot account (optional).** Mission history, Smart
Map rooms, favorites and consumable parts are read from iRobot's cloud once a
day and right after each mission: about a minute after Roomba+ records its end, and while
iRobot's cloud has not caught up, again at about 2, 4, 8, 15, 30 and 45 minutes after the end. A change made only in the
iRobot app, such as a renamed room, can therefore take up to a day to appear.
The robot itself stays on the local connection either way.

**Prime robots (cloud only):**

| Data | How it updates |
|---|---|
| Status, activity, live map and position | Pushed by iRobot's cloud as they change |
| Mission history | At startup, after each mission and every 6 hours |
| Consumable parts | Every 6 hours |
| Schedules, room names, quiet hours, favorites | Every 15 minutes |

While a robot is unavailable, Roomba+ also asks for its status itself: at once,
then after 1, 2, 4 and 8 minutes, then every 15 minutes, until it is back.

A command from Home Assistant goes out at once; the state change it causes
arrives by push. A Classic robot without an account generates no traffic beyond
its own local connection.

## What is in a diagnostics download

**Applies to:** all robots

This is the part worth reading before you send one to anybody, including to
this project.

**Removed automatically:**

```
irobot_username · irobot_password · password · blid
```

Any key whose name contains `password`, `passwd`, `secret`, `token`,
`apikey`, `privatekey`, `credential` or `passphrase` is replaced at every
depth of the file, whatever the section. A field added by a future
firmware is covered by the same rule rather than needing to be listed.

Your BLID is also replaced wherever it appears inside nested values, not only
where it is a key — including inside topic strings and URLs.

**Left out unless debug logging is on for Roomba+:** the robot's last
position and the path of the last mission, both in millimetres from the
dock. Together they draw your home's floor plan. The download says they
exist; turn on debug logging before downloading when a map question needs
them.

**NOT removed, because the download is useless without it:**

- **Room and zone names** — your own names for your own rooms
- **Schedules** — the days and times your robot runs, which describes when
  your home is likely empty
- **Map geometry** — room outlines and sizes, which is a floor plan
- **Mission history** — when the robot ran, for how long, and where
- **Capability flags and firmware versions** — identifies the model, not you
- **The last log lines of Roomba+ and its libraries** (`recent_log`): up to
  300 lines and the 50 latest warnings and errors with how often each came,
  kept in memory since Home Assistant started. The address of the robot,
  the account, passwords, tokens and robot ids are redacted; room names stay
- **Commands Roomba+ sent**: the last dozen, with their time,
  the rooms or zones named, and whether each reached the broker. This is
  what makes "it did nothing and reported no error" diagnosable at all

If any of that matters to you, edit the file before sending it, or send the
part that is relevant. **A partial download is more useful than none**, and
several of this project's investigations were solved from a single block.

The one thing worth saying plainly: nothing in a diagnostics download
identifies you personally unless your own room or zone names do.

## What is in a mission recording

**Applies to:** all robots

There are two, with the same content:

- **The last cleaning** of each robot, recorded by itself and kept on your
  disk until the next cleaning replaces it. Configure → Behavior → *Record the
  last cleaning* turns it off, and deletes it. Only an administrator can
  download it (Configure → *Share the last cleaning*), and **Roomba+ sends it
  nowhere**: it leaves your system when you attach it to a report.
- **One you start yourself** (`roomba_plus.mission_recording_start`), kept in
  memory, never on disk.

A recording holds the state fields the mission logic
reads, with robot ids, addresses, e-mail addresses and tokens redacted and
map ids replaced by `map-1`, `map-2`. With a Smart Map, the rooms of the
active map by id, room type and time estimate. On a Prime robot, the
mission's timeline and the cloud's record of it and of the few before it,
without room outlines. No
names of rooms or anything else, no network details, no schedules.

**It keeps the robot's positions**, in millimetres from the dock. That is
what makes it replayable, and over a whole mission it traces the floor plan
of your home. A report on GitHub is public, and so is a file attached to it.
[In full →](reference/status-and-controls.md#mission-recording)

## Getting rid of it

**Applies to:** all robots

Deleting the config entry removes every store listed above. Nothing survives
in the integration's own files.

What Roomba+ cannot remove is anything held by **iRobot** — mission history,
maps and schedules live on their servers, and this integration only reads
them. Deleting the integration does not delete anything from your iRobot
account.

---

[Documentation home](README.md) · [Troubleshooting](TROUBLESHOOTING.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
