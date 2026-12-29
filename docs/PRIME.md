[Roomba+](../README.md) › [Documentation](README.md) › V4/Prime robots

# Roomba+ — V4/Prime robots

iRobot's newer robots — the Combo and Plus 400 series, the Combo 105 and 505,
the Roomba Max 705, the Roomba Mini and similar — use a different protocol, called *Prime* or
V4 here. They have no local connection: everything goes through iRobot's
cloud, using the same account and servers as the iRobot app. Roomba+ talks to
them through its companion library
[roombapy-prime](https://github.com/johnnyh1975/roombapy-prime).

Prime support has been stable since 4.0.0 and is tested by field testers on
several models and accounts. Since 4.6.0 a Prime robot gets the entities a
Classic robot has wherever it reports the data; what still differs, and why,
is listed per section in
[Which generation has what](reference/robots.md#which-generation-has-what).

**Applies to:** Prime robots. For 13 entities Classic has too, a Prime
robot set up from 4.8 on gets Classic's ids; one set up before keeps
`prime_` in them ([the list](reference/entities.md)). Other Prime ids keep
`prime_`, also where Classic has a similar entity (*Empty bin*,
`button.<robot>_prime_empty_bin`).

---

## Contents

- [Setting one up](#setting-one-up)
- [What works](#what-works)
- [What Prime shares with Classic](#what-prime-shares-with-classic)
- [What is not there](#what-is-not-there)
- [Not yet confirmed on a robot](#not-yet-confirmed-on-a-robot)
- [How data is updated](#how-data-is-updated)

---

## Setting one up

Settings → Devices & services → Add integration → **Roomba+** → **Set up with
my iRobot account**. Each Prime robot on the account becomes its own entry. The
account's Classic robots are offered alongside them under **Discovered**, and
need no press of the HOME button because their password comes from the account.

There is nothing to discover on your network for a Prime robot, so the
"add manually" path does not apply to it.

---

## What works

<img src="images/prime-map.png" alt="The map of a Prime robot after a run: the living room vacuumed in green, the bathroom mopped in blue, the kitchen both in teal, and the drive between them in grey" width="420">

<sub>The map after a run, drawn for an invented home.</sub>

**Control**

- Start, pause, stop, return to the dock, and **locate**: an audible chime,
  without moving the robot.
- **A start on a paused robot resumes its mission**: `vacuum.start`, and
  `roomba_plus.smart_start` without rooms. Once the mission has been stopped,
  a start begins a new one.
- **Rooms by name** — `roomba_plus.clean_room`, with two-pass per room, and
  rooms from every saved map, so an automation works whichever floor the
  robot is parked on. Names match accent-tolerantly
  ("kuche" finds "Küche").
  A room merged away or deleted in the app leaves the lists the next time the
  map is read; past missions keep its name.
- **Zones** — `roomba_plus.clean_zone`, by name or id. The iRobot app no
  longer makes zone favorites; this is the way to send a robot to a zone from
  Home Assistant.
- **A room and zone select with a clean button**, across every map.
- **Favorites** — a button each, a `favorites` attribute on the vacuum, and
  `roomba_plus.run_favorite` keyed on the favorite's id, so renaming it in the
  app does not break an automation. A favorite carries its map, so it reaches
  a room on another floor.
- **Cleaning mode** (vacuum, mop, both) as a select that the next start uses
  for every room; **pad wetness** as a select where the robot has a wetness
  choice; **SmartScrub** per room through `clean_room`; **suction level** as a
  select and as the vacuum's fan speed. Suction level and pad wetness are sent
  with each start from Home Assistant as the app sends them (see below).
- **Settings as switches** — child lock, eco charging, two-pass cleaning,
  extra suction, and one switch per schedule.
- **Empty bin**, as a button, where the dock can empty the robot.
- **Quiet hours** (do not disturb) and the schedule as a calendar you can edit:
  `calendar.<robot>_schedule` (`_prime_schedule` if the robot was set up before 4.8). Weekly schedules only; others are skipped
  rather than shown on a guessed date.

**Maps**

- **Live cleaning map** — the path drawn as the robot cleans, on the map it is
  using. Where the robot labels its paths with the cleaning mode, vacuumed,
  mopped and both are drawn in their own colours, and paths it only drove along
  are grey.
- **Rooms map** with outlines and names, ready at once because the cloud hands
  over finished polygons, with xiaomi-vacuum-map-card calibration.
- **A floor plan of each saved map** (off by default), and virtual walls read
  from the account.

**Status and history**

- Activity, battery, bin, mop tank, detected pad, runtime, firmware, dock,
  pad-wash and pad-dry status, and the robot's own connection to iRobot's cloud.
- **The error the robot reports**, in iRobot's own words in all eight
  languages, with the stale-error suppression Classic uses, and the robot's
  reasons for refusing a start.
- **Mission sensors and history** (since 4.6.0) — start, elapsed time,
  recharge and expiry, the last mission and its result, missions and
  completion rate over 30 days, the last error, the presence sensors, and a
  mission archive of up to 800 missions in the backup.
- **Room progress** for missions started in the app or by a schedule, from the
  mission timeline.
- **Events** — mission started, mission result, room completed, stuck and the
  command events, as on Classic.
- **A device tracker** with the room and its Home Assistant area.
- **Cloud stream times** — four diagnostic sensors (off by default) saying when
  each cloud stream last delivered.

**Maintenance**

- The maintenance list, calendar, events and repairs Classic robots have, with
  the parts and intervals from iRobot's cloud, in the app's own units: hours,
  routines, evacuations.

**Capability-gated entities.** An entity your robot cannot support — a mop pad
on a vacuum-only model, a pad-wash dock it does not have — is not created at
all. The diagnostics download names the flag that decided it.

## What Prime shares with Classic

Feature parity is the goal: a Prime robot gets every entity whose data it reports, built
from the same descriptions as on Classic. Each is created once its field has arrived;
several are declared by the Prime app and not yet seen from a robot.

- **Sensors** from the robot's state: mission start time, mission elapsed time, mission
  id, recharge and expiry time (time and minutes), average mission time, lifetime
  completion rate, dock contact chatters, dock knockoffs. From the mission history:
  missions in the last 30 days, 30-day completion rate, last mission area, the last
  mission summary (rooms named as on the map), the last error code and time, and the
  presence sensors. Also the optional raw state (the shadows, merged as the diagnostics
  show them).
- **Analytics from the mission history**, the same formulas as on Classic over the last
  30 days: cleaning performance, cleaning analytics, event counts, missions per charge
  and stuck events. Prime reports how long a mission recharged, not how often, so a
  mission with recharge time counts as one recharge and *Event counts* has no
  `recharges`.
- **Robot health score and its trend**, from the speed trend, anomalous missions and
  stucks. Battery capacity and edge coverage are Classic readings, so the breakdown
  lacks them.
- **Room areas and room accessibility**, from the room outlines the rooms map reads;
  both stay empty while `image.*_rooms_map` is disabled. Accessibility compares each
  room's cleaning time per m² with the robot's other rooms; Classic adds coverage and
  stuck spots from its position grid.
- **Dirt correlation** with outside sensors (Configure → Behavior), from the mission
  records' dirt detects, **Status – Next clean** from the weekly schedules, and
  **Repeat last mission**: the rooms and zones of the newest mission that named them,
  on its map and in its cleaning mode, or a plain start after a whole-home mission.
- **The last error** is the newest stored mission that ended in error: a Prime mission
  record has no error result of its own, only the error the mission timeline raised on
  a mission that ended stuck. It is read at startup and after each history sync. The
  error the robot reports right now is `sensor.*_error` (`sensor.*_prime_error` if the robot was set up before 4.8).
- **Binary sensors**: mission active, mid-mission recharge, firmware updated (the version
  read at startup is the baseline), maintenance due, start blocked (blocking sensors
  configured), demand clean blocked (demand cleaning on). The Prime start-blocked sensor
  that reads the robot's own blocking codes stays beside the blocking-sensor one.
- **Events**: all of them, `roomba_plus_stuck` included (the robot reports
  `phase: stuck`); the map retrain events are Classic only.
- **Room progress for missions started elsewhere**: the rooms the mission timeline names
  become the list, in the order the robot enters them; there is no forecast of the
  rooms still to come ([Progress and time estimates](explanations/estimates.md)).
- **Mission archive and path**: up to 800 missions from the cloud history, filled at
  each history sync, in the backup (`create_backup`/`restore_backup`) and removed with
  the entry. `GET /mission/{n_mssn}/path` answers from it, with the rooms named as on
  the map.
- **A floor plan for each map**: [Maps and dashboards](guides/dashboards-and-maps.md#a-floor-plan-for-each-map).

**Still Classic only, with the reason:**

| Entity | Why not on Prime |
|---|---|
| `dock_charge_aborts` | `bbchg.aborts` is declared by the app and not seen from a robot |
| `problem_zone`, `consecutive_clean_skips` | No room per stuck mission; no schedule skip detection on Prime |
| `mqtt_stale`, `cloud_connected` | A Prime robot has no local connection to fall silent; `binary_sensor.*_connected` covers the cloud side |

Every entity and the robots that get it: [Entities](reference/entities.md).

---

## What is not there

- **Power off, spot clean, map training.** No Prime command for them is known.
  They are absent rather than shown and not working.
- **Wi-Fi signal and IP address** — a Prime robot sends no `signal` or
  `netinfo`. **Navigation statistics** have not been seen from one.
- **Layout-change detection, coverage map, stuck hotspots** — they are built on
  the local position grid of Classic robots.
- **Repairs that need the local connection or position data** — layout
  changes, the zone-naming prompt, the conflict with the built-in Roomba
  integration. The maintenance repairs work on Prime.
- **Schedule hold** is deliberately not offered: the robot accepts the setting
  and runs its schedule anyway, so a switch would say something false.

---

## Not yet confirmed on a robot

These work as far as the cloud confirms — the write is accepted and read back —
but their effect on the robot has not been observed:

- the settings for eco charging, two-pass cleaning and extra suction (child
  lock is confirmed: the robot announces it). Two passes for the rooms of one
  start are confirmed;
- the **suction level select** and the vacuum's **fan speed** as such. They
  send the level [the way `clean_room` does](#how-a-suction-level-is-sent),
  and with `suction_level` there a Roomba Mini cleaned at the level sent;
- the **pad wetness select**, the same way since 4.9: it no longer writes
  `rw-settings`, which the app never writes; a level picked goes with the
  next starts from Home Assistant, for the rooms that mop, under the key the
  app uses for the robot's `cap.ppWetLvl`, once the robot has reported it.
  Whether the robot mops with the wetness sent has not been seen yet;
- the carpet boost setting;
- whether the robot keeps to quiet hours;
- marking a part done, which resets it at iRobot as the app does;
- the upper pad-wash range on some docks;
- a virtual-wall write that changes the list. Every confirmed write resent the
  existing walls unchanged, and the command replaces the whole list, so a
  partial list deletes what it leaves out.

Uploading a changed map is not built.

### How a suction level is sent

**Applies to:** Prime

A level picked on the suction select or the fan speed goes with the next
starts from Home Assistant, per room and at the top of the start's own
settings, as the app sends it. The robot's stored suction setting
(`rw-settings`) is not written: the iRobot app never writes it, and a
lowered level often came back one step higher (#279).

- **Starts that carry it:** room starts (`clean_room`, room buttons, zones,
  *Repeat last mission*) and a whole-home *Start* in a cleaning mode or on a
  robot that only vacuums. Every room that is vacuumed gets it; a room that
  is only mopped gets none.
- **Starts that stay without one:** a paused mission that is resumed,
  `smart_start` without rooms, and a start while the robot's rooms are not
  known.
- **Without a pick** nothing is sent, and each room keeps its own level from
  the app.
- **The pick holds** until the robot starts again, from here or the app. The
  select shows it, else the level of the robot's last start; the stored
  setting is the suction level sensor's.
- **The options** are 1 up to the robot's `cap.suctionLvl`, named *Low*,
  *Medium*, *High*, *Maximum*. The option keys of 2, 3 and 4 stay `light`,
  `normal`, `deep` until 5.0, for automations that name them; 1 is `low`.

---

## How data is updated

| Data | How it updates |
|---|---|
| Status, activity, live map and position | Pushed by iRobot's cloud as they change |
| Mission history | At startup, after each mission and every 6 hours |
| Consumable parts | Every 6 hours |
| Schedules, room names, quiet hours, favorites | Every 15 minutes |

A command sent from Home Assistant goes out at once; the state change it causes
arrives by push. All the Prime robots of one iRobot account share one cloud
connection (since 4.5.4).

The protocol work behind each confirmed piece is in the
[release notes](../release-notes/).

---

[Documentation home](README.md) · [Troubleshooting](TROUBLESHOOTING.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
