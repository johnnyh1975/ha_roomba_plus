[Roomba+](../README.md) › [Documentation](README.md) › Upgrade Notes

# Roomba+ — Upgrade Notes

What changes for you when you update, version by version. Only versions with
something to do, a change you will notice, or a sensor that needs time to learn
are listed; most releases need nothing beyond updating.

**Coming from:**

| Your version | Read |
|---|---|
| 4.7.x | [4.8.0](#v480--from-v47x) |
| 4.7.0 | Nothing to do for 4.7.1 |
| 4.6.13 | [4.7.0](#v470--from-v46x) |
| 4.6.12 | [4.6.13](#v4613--from-v4612), then 4.7.0 |
| 4.6.11 | [4.6.12](#v4612--from-v4611), then 4.6.13 and 4.7.0 |
| 4.6.10 | [4.6.11](#v4611--from-v4610), then 4.6.12, 4.6.13 and 4.7.0 |
| 4.6.9 | [4.6.10](#v4610--from-v469), then 4.6.11 to 4.6.13 and 4.7.0 |
| 4.6.8 | [4.6.9](#v469--from-v468), then 4.6.10 to 4.6.13 and 4.7.0 |
| 4.6.7 | [4.6.8](#v468--from-v467), then 4.6.9 to 4.6.13 and 4.7.0 |
| 4.6.6 | [4.6.7](#v467--from-v466), then 4.6.8 to 4.6.13 and 4.7.0 |
| 4.6.5 | [4.6.6](#v466--from-v465), then 4.6.7 to 4.6.13 and 4.7.0 |
| 4.6.4 | [4.6.5](#v465--from-v464), then 4.6.6 to 4.6.13 and 4.7.0 |
| 4.6.3 | [4.6.4](#v464--from-v463), then 4.6.5 to 4.6.13 and 4.7.0 |
| 4.6.2 | [4.6.3](#v463--from-v462), then 4.6.4 to 4.6.13 and 4.7.0 |
| 4.6.1 | [4.6.2](#v462--from-v461), then 4.6.3 to 4.6.13 and 4.7.0 |
| 4.6.0 | [4.6.1](#v461--from-v460), then 4.6.2 to 4.6.13 and 4.7.0 |
| 4.5.x | [4.6.0](#v460--from-v45x), then 4.6.1 to 4.6.13 and 4.7.0 |
| 4.4.x | [4.5.0](#v450--from-v44x), then 4.5.3, 4.5.4 and 4.6.0 to 4.6.13 and 4.7.0 below |
| 4.3.x or older | The notes of your line under [Older versions](#older-versions), then everything above them |

Release notes, with everything that changed in each version:
[GitHub Releases](https://github.com/johnnyh1975/ha_roomba_plus/releases).

---
## v4.8.0 — from v4.7.x

Nothing to do. Your entity ids, automations and options stay as they are.

What you may notice:

- **Configure has a shorter menu.** *Connection settings* is split into
  *Map* and *Behavior*, and the room and zone steps are under *Rooms &
  zones*. Every option keeps its value.
- **Entity names follow one pattern**, *Group – Name*: *Missions –
  Canceled* instead of *Missions canceled*, *Wi-Fi – Signal*, *Dock –
  Knockoffs* and so on. Only the names change, not the ids; a name you gave
  an entity yourself stays.
- **The same thing sits in the same place on Classic and Prime.** On
  Prime, *Status – Error* and the part sensors moved from *Diagnostic* to
  the sensors, the *Cleaning mode* sensor went to *Diagnostic*, and *Action
  – Find robot* and *Action – Empty bin* are with the controls on both.
- **A new setup starts with fewer entities.** Sensors that repeat a select
  (*Setting – Cleaning passes*, *Setting – Carpet boost*, *Suction level*),
  repeat another sensor (*Tank level*, *Tank present*) or are rarely read
  (*Mission – Recharge time*, *Dock – Firmware version*, *Recent edge
  coverage ratio*, *Diagnostics reset counters*) start disabled. A robot
  you have now keeps them as they are; turn one on on the device page.
- **Actions take the robot as their target.** The action editor shows the
  robot picker; YAML with `entity_id` under `data` keeps working.
- **Maintenance on Prime has a done button per part**, and the
  `reset_*` actions do what `roomba_plus.maintenance_done` does.
- **A Prime robot set up from 4.8 on gets the Classic ids** for the 13
  entities both generations have: `sensor.<robot>_phase` instead of
  `_prime_phase`, `calendar.<robot>_schedule` instead of `_prime_schedule`
  and so on ([the list](reference/entities.md)). A robot you have now keeps
  its ids. If you remove a Prime robot and add it again, it comes back
  with the new ids: check automations that name a `_prime_` id.
- **New on Prime:** the 30-day analytics (cleaning performance, cleaning
  analytics, event counts, missions per charge, stuck events), the robot
  health score and its trend, room areas and accessibility, the dirt
  correlation (Configure → Behavior), *Status – Next clean* and *Repeat
  last mission* ([Prime](PRIME.md#what-prime-shares-with-classic)).
- **A stuck pattern goes away** when the robot has not been stuck there
  for 180 days.
- **The Prime suction levels are called Medium, High and Maximum**, as in
  the app. The select's option values stay `light`, `normal` and `deep`.

---
## v4.7.0 — from v4.6.x

Nothing to do, unless something of yours reads one of the values below.

What you may notice:

- **The tracker's `map_x_mm`/`map_y_mm` change** on Classic Smart Map robots
  that are asked for their position (`position_source: request`): they now
  give the point where `image.<robot>_rooms_map` draws the robot, without
  the x/y swap of before. An automation or a card of your own that placed
  the robot from them should now be right without a correction; one that
  swapped them back has to stop doing so. `x_mm`/`y_mm` are unchanged.
- **The rooms maps are transparent outside the rooms**, so they show your
  dashboard's background instead of a dark square. Walls are mid-grey and
  labels have a dark edge.
- **Events that fire once per occurrence remember this over a restart**
  (stuck pattern, error and cancellation recurrence, mission anomaly). Each
  pattern that is current fires once more after the update, then stays
  quiet until it changes.
- **Commands.** Every start and room command is built in one place now:
  - `vacuum.send_command` with rooms but no known map is refused; it used to
    clean the whole house;
  - a map version that cannot be found is left out of the command instead
    of being sent empty;
  - on Prime, a single `cleaning_mode` applies to every room, and a room
    without one gets the select's mode;
  - on Prime, a start the cloud does not confirm (pad drying, dirty-room
    clean, smart start) raises an error.
- **A 600-series Classic robot gets the 600 profile** (it got the 900's).
  If it reports battery statistics, its battery capacity baseline is
  learned again once.
- **New actions**: `roomba_plus.mission_recording_start`, `…_stop`,
  `…_get` and `roomba_plus.exclude_mission_from_learning`.
- **New option and sensor** for Classic robots with a camera and an iRobot
  account: *Fetch the obstacle review* (off by default) and
  `sensor.<robot>_obstacle_review`. Switching the option reloads the
  integration.
- **Prime rooms that were merged in the app are no longer offered.**

---
## v4.6.13 — from v4.6.12

Nothing to do.

What you may notice:

- **Configure → Rooms & zones → Manually enter Smart Map zones** is in the menu of Classic
  Smart Map robots; it was described here before but not offered.
- **On a Prime robot, the binary sensor for a fault that stops a start is
  called *Fault blocks start*** instead of a second *Start blocked*. Its
  entity id stays the same.
- **Warnings in the log start with the robot's name**, and the events
  `roomba_plus_all_away` and `roomba_plus_person_detected_during_clean`
  carry `entry_id` and `name`.
- **The diagnostics leave out the robot's last position** unless debug
  logging is on for Roomba+, as they already did for the mission path.

---
## v4.6.12 — from v4.6.11

Nothing to do.

What you may notice:

- **Repair issues about one robot start with its name**, in every
  language. With several robots, each now has its own runtime-counter,
  obstacle-zone, new-rooms and layout-change issue; before, one robot's
  check could clear or replace another's.
- **On a Classic Combo whose pad the iRobot cloud counts** (j9+ and
  similar), the pad appears among the maintenance entries; marking it
  done resets iRobot's count, as the app does.

---
## v4.6.11 — from v4.6.10

Needs roombapy-prime 0.9.5; Home Assistant installs it with the update.
Nothing else to do.

What you may notice:

- **With three or more Prime robots on one account**, their status
  updates again: before, the cloud refused part of the connection's
  subscriptions and the entries looked docked while their status refresh
  failed.

---
## v4.6.10 — from v4.6.9

Nothing to do.

What you may notice:

- **A new button, Record dock here**, under *Configuration* on a Classic
  robot with a cleaning map: it moves the dock on the map to where the
  robot stands, while it is on its dock.

---
## v4.6.9 — from v4.6.8

Needs roombapy-prime 0.9.4; Home Assistant installs it with the update.
Nothing else to do.

What you may notice:

- **An Essential set up over the iRobot cloud before 4.6.6 runs again**,
  as it did up to 4.6.5, with a repair issue that says how to move it to
  the local connection. If you already moved it, nothing changes.

---
## v4.6.8 — from v4.6.7

Nothing to do.

What you may notice:

- **A Classic robot that could not connect since roombapy 2** (some 600
  series, apparently the Combo Essential) connects. If you kept such a
  robot on the built-in integration or an older copy of it, Roomba+ can
  now take it over.
- **The robot on the live map is magenta**, not blue.
- **Keep-out zones and observed obstacles** appear on a live map drawn
  from requested positions.

---
## v4.6.7 — from v4.6.6

Nothing to do.

What you may notice:

- **A failed local connection no longer locks the robot out** until Home
  Assistant restarts. If adding or reconfiguring a robot fails, wait about
  ten seconds before the next try.
- **An Essential still set up as a Prime robot** fails setup with a
  message saying what to do: *Reconfigure* the entry with the robot's IP
  address.

---
## v4.6.6 — from v4.6.5

Needs roombapy-prime 0.9.3; Home Assistant installs it with the update.

**A Vac or Combo Essential added from the iRobot account** was set up as a
Prime robot, cloud only: it received commands, but its state never changed
after the first reading. New setups take the local connection now. An
existing entry does not move by itself: *Reconfigure* it with the robot's
IP address and leave the password empty, or delete it and add the robot
again. If Home Assistant's built-in Roomba integration still has the
robot, disable that entry first.

What you may notice:

- **Prime: a room clean started in the iRobot app has a plan** in Home
  Assistant: current room, next room and remaining time follow the rooms
  it was sent to. A mission running during the update keeps what it had.

---
## v4.6.5 — from v4.6.4

Nothing to do. What you may notice:

- **Favorites and *Repeat last mission* send the map's current version.**
  A favorite that stopped working after a map retrain starts again.
- **On the cleaning path of a Smart Map robot without its own position,**
  the dock moves to where the robot docks, after its first drive home.

---
## v4.6.4 — from v4.6.3

Nothing to do. What you may notice:

- **On Smart Map robots without positions,** the current room no longer
  moves when the robot drives off the dock or docks; 4.6.3 meant to do
  this and did not.
- **The vacuum's `error` and `error_code` attributes** are gone once the
  robot rests after a failed mission, as the error sensor's value is. An
  automation that read them on the dock no longer sees the old error.
- **Prime: a robot whose cloud refuses one of its named shadows sets up.**
  The log has a warning naming the shadow; what reads it stays empty.

---
## v4.6.3 — from v4.6.2

Nothing to do. What you may notice:

- **Area cleaned today can be higher.** It now adds the area of every run
  of the day, not only completed ones. The clean streak and the completion
  rate are unchanged.
- **Prime: runs shown as unknown get a result** at the next history sync:
  stuck, or cancelled for a run that stopped short of its plan. The
  mission counts of past days change with them.
- **A robot sent home is recorded as soon as it docks.** An automation
  that waited for `roomba_plus_mission_completed` after sending the robot
  home gets it right away.
- **On Smart Map robots without positions,** the current room no longer
  moves when the robot leaves the dock or heads home.

---
## v4.6.2 — from v4.6.1

Nothing to do. Home Assistant installs **roombapy-prime 0.9.2** with the
update. What you may notice:

- **A zone clean is followed zone by zone** on Smart Map robots whose
  cloud map carries the zones' outlines. The current-room sensor and the
  room states move from zone to zone, also within one room. Without
  outlines, nothing changes.
- **Prime: if a renewed login moves the robot to another topic prefix,
  the entry reloads once** to rebuild the connection, at most once in four
  hours. A reload in the log with *topic prefix changed* is this.

---
## v4.6.1 — from v4.6.0

Nothing to do. What you will notice:

- **Rooms take their area from Home Assistant's mapping** (*Map vacuum
  segments to areas*), as described for 4.6.0: in `get_rooms`, the
  current-room sensor, the room events and the device tracker. 4.6.0 never
  read the mapping and matched room names to area names instead. A room
  mapped to an area of another name now gets the mapped area, and its
  *last vacuumed* and *last mopped* sensors appear after the update. Area
  aliases you added as a workaround can stay; the mapping comes first.
- **Prime: the cleaning mode on the select applies to every room** of a
  room clean that names no mode, such as one started from the card.
  Before, only the first room got it.

---
## v4.6.0 — from v4.5.x

Nothing to do. What you will notice:

- **New entities on Prime robots**, those Classic already had: sensors for the
  mission (start, elapsed, id, recharge and expiry), the lifetime mission figures
  and the dock counters, each appearing once the robot reports its field; binary
  sensors for mission active, mid-mission recharge, firmware updated, maintenance
  due and, where configured, start blocked and demand clean blocked; the last
  error, the last mission summary and the presence sensors; the stuck event
  entity; a disabled floor plan of each map. See
  [Prime robots: what Classic already had](FEATURES.md#prime-robots-what-classic-already-had-460).
- **Three new event entities on both generations**: `event.<robot>_mission_result`,
  `event.<robot>_command` (command not delivered, state frozen) and, on Prime,
  `event.<robot>_stuck`.
- **A command the robot ignores is sent once more**, when the robot is idle and
  reports no reason for refusing it. The option *Send an ignored command once more*
  turns this off. Prime is watched as well now, with 60 s instead of 20 s, and
  every start Roomba+ sends is: also `vacuum.clean_area`, `send_command`
  with `start`, `run_favorite`, `smart_start`, `auto_clean_dirty_rooms`,
  demand cleaning, the zone and favorite buttons and *Repeat last mission*.
- **Fewer device triggers in the picker.** Triggers that could never fire for a
  robot are no longer offered: on Prime `bin_full`, `health_score_drop` and the map
  retrain triggers, and `start_blocked`, `maintenance_due` or `firmware_updated`
  where the robot lacks their entity. An automation that already uses one keeps
  working as before — it did not fire then either. `start_blocked` fires on Classic
  now; it never did.
- **Room progress on Prime for missions started in the app** or by a schedule:
  the current room and the rooms visited, from the mission timeline.
- **`roomba_plus_start_blocked` and `roomba_plus_start_timeout` name the robot**
  (`entry_id`, `name`) and show on `event.<robot>_command`. An automation that
  listened to them still works; it can now filter by robot.
- **Prime: the mission's initiator is a word again.** It held the text of the
  whole command (with the robot's and the map's ids) in the last mission
  summary, the REST history and the diagnostics. Stored missions are
  repaired at the next history sync, which also adds the rooms each
  mission was asked to clean.
- **Prime keeps a mission archive** of up to 800 missions, seeded from the
  stored missions at the first start and in the backup.
- **New actions**: `roomba_plus.retry_missed_rooms`, and
  `roomba_plus.debug_capture_start` / `_stop` / `_get` for a redacted debug log
  without editing `configuration.yaml`.
- **Response actions** `get_rooms`, `get_missions`, `get_mission` and
  `plan_clean`, on both generations. See
  [Missions for scripts and Assist](FEATURES.md#missions-for-scripts-and-assist-460).
- **`event.<robot>_mission_started`** and the bus event
  `roomba_plus_mission_started`, both generations.
- **`roomba_plus_room_completed` has two more fields**, `area_id` and
  `area_name`. A template comparing the whole payload sees them; one reading
  single fields does not.
- **New sensors on both generations**: `current_room` and
  `estimated_end_time` beside mission progress, and, off by default, an
  *area last vacuumed / mopped* pair per mapped HA area. On Prime, four cloud
  stream sensors, off by default.
- **The last mission summary shows the battery** the mission used. Its
  `battery_start_pct` and `battery_end_pct` existed before and were always
  empty; missions stored before 4.6.0 stay without them.
- **Blueprints appear under `blueprints/automation/roomba_plus/`** after the
  first start. If you imported them before, nothing is doubled.
- **A new option**, *Send home after a pause*, off by default.
- **`binary_sensor.*_layout_change_detected` turns off** where it still
  showed spots from 4.5.3, when room cleans counted as misses everywhere
  else. Those spots are dropped once on the first start; the rest of the
  layout history is kept.
- **A short top-up on the dock no longer counts toward the battery-contact
  trend.** A charge counts once it reached a full battery or lasted two
  hours, so missions sent out back to back no longer raise
  *battery contact suspect*.
- **Lifetime counters keep their value across a restart** (*Total time*,
  mission counts, average duration, charge cycles and the other lifetime
  counters). A robot that does not send them again on reconnect, such as a
  600, showed *Unknown* until its next mission; now they show the count from
  before the restart until the robot reports again. Live values (battery,
  phase, signal) are not kept.
- **A robot on a plain charging dock no longer counts as having a Clean
  Base.** Its Clean Base bag is no longer reported due, and the Clean Base
  sensors are not created for it. Those created before stay in the entity
  registry as unavailable; delete them under Settings → Devices & services →
  Entities.
- **A Prime room clean whose sending the cloud did not confirm fails the
  action** with an error, as the plain start, stop and dock commands already
  did. The robot may still have received it, so check its state before
  starting again. Such a start is not sent a second time.
- **The choices in the action editor are translated**: cleaning mode, pad
  wetness, weekdays, schedule frequency and the maintenance action. The
  editor now writes the frequency in lower case (`weekly`); automations with
  `WEEKLY` keep working.
- **The documentation is arranged by task.** Links to the old sections of
  the feature reference still land on a table that says where each went.

---
## v4.5.4 — from v4.5.x

Nothing to do. Two visible changes:

- **With more than one Smart Map, the rooms map can show another map
  than before.** It shows the map your last command went to; without
  such a command, the map edited most recently. Before, it showed the
  map the iRobot cloud listed first. A robot with one map shows the same
  map as before. Commands and the room list are unchanged.
- **New, disabled: a floor plan of each map** (`image.<robot>_floor_plan_<map>`).
  Nothing appears and nothing is read from the cloud until you enable one.

**Layout-change repairs come one per area now**, and only missions sent
everywhere count towards them. Repairs left over from room cleans go at
the next check or restart.

**Two or more Prime robots on one account share one connection now**
(roombapy-prime 0.9.0; 4.5.4 needs 0.9.1). Before, they dropped each
other every few seconds. Nothing to do.

**A Roomba j8+ added from the iRobot account** was set up cloud-only:
its SKU was missing from the table, and it took the Prime path. New
setups take the local path now. An existing entry keeps working over the
cloud; to move it to the local connection, *Reconfigure* it with the
robot's IP address and leave the password empty.

Two maintenance fixes take effect by themselves:

- **A learned replacement interval can change.** A gap between two part
  resets shorter than a quarter of the part's series interval (13 h for a
  52 h filter) is no longer learned. If a reset pressed twice, or a part
  swapped early, had taught a part a life of a few hours, its interval
  goes back to the series value with the update.
- **The hour meter is kept across restarts.** The maintenance figures
  count with the last reading Roomba+ saw until the robot sends a new
  one. It is first kept from the first message that carries the hours
  after the update; on a 600, that is its next mission.
- **"Vacuum segments have changed" may appear once more** on a Classic
  robot with zones: a zone whose number no room has was also offered as
  a room, and that duplicate is gone. Open the repair and save. If you
  had mapped such a duplicate to an area, map the zone entry instead.

---
## v4.5.3 — from v4.5.x

- **A 600-series Roomba added through the iRobot account** (SKU starting
  with `R6`, such as a 694) was set up as a Prime robot, cloud only, and
  its state never changed. Delete that entry and add the robot again,
  from the account or by its IP address: it is set up on the local
  connection now.
- **Wi-Fi health changes value.** It read the histogram the wrong way
  round, so a strong signal showed a low value and a weak one a high
  value. An automation or alert on it needs its threshold checked;
  `weakest_bucket_observed` now counts bars as documented (0 = none,
  4 = full).

---
## v4.5.0 — from v4.4.x

Maintenance was rebuilt around one set of entries (see
[Maintenance & health](FEATURES.md#maintenance--health)). What changes for
an existing installation:

- **The maintenance settings moved** from Configure → Settings to
  Configure → Maintenance → Settings: the to-do list, cleaning reminders
  and pets. Their values are kept.
- **The collective repair issue "Maintenance is overdue" is gone**, and an
  open one is removed at the first start. The status sensor
  `sensor.{name}_maintenance`, the to-do list and `event.{name}_maintenance`
  say what is due; a repair issue per overdue part can be switched on
  under Configure → Maintenance.
- **Your entities stay as they are.** A new installation creates "last
  replaced", "wear rate", "days until due" and the battery, wheel,
  contact and bin buttons disabled; on an existing one, *Hide the
  maintenance diagnostic entities* does the same for the first three on
  request. Check dashboards and automations first: hidden entities stop
  updating.
- **The remaining hours can change.** They now follow the series profile
  the due check already used, and iRobot's counters on every cloud poll
  instead of only at start-up.
- **"Pad replaced" leaves robots without a pad** (it was on every Classic
  robot and moved the main-brush counter).
- **The Prime to-do list can be ticked off** -- the reset goes to iRobot.
- The to-do item ids are unchanged. The descriptions link our care
  guide first; the link to iRobot's guide reads "iRobot's guide".
- **900-series (Roomba 980 and others without Smart Map): rooms learned
  again, only if yours look wrong.** 4.5.0 keeps a robot that was carried
  back to its dock out of the rooms, splits two named rooms that merged,
  and draws a door only where the robot actually drove through. What the
  room detection learned before stays, though: a smeared map or a door
  in a wall does not go away by itself. If your rooms look wrong, start
  them afresh:
  1. Stop Home Assistant (a running one writes the files back).
  2. In `/config/.storage/`, delete `roomba_plus_grid_<entry id>` and
     `roomba_plus_roomseg_<entry id>`, and `roomba_plus_zones_<entry id>`
     if there is one. The entry id is in the address of the device's
     integration entry; keep a copy if you want to go back.
  3. Start Home Assistant. Rooms appear after three runs that start at
     the dock (a run ending in an error counts). Name them again under
     Configure → Rooms & zones; the old names are gone with the files.

  Doors show up once the robot has driven through them. Your missions,
  statistics and maintenance are not affected. If your rooms look right,
  leave the files alone.
- **A Classic robot's error text is the Classic app's** (roombapy-prime
  0.8.2, installed with this version). The error sensor's state changes
  for 44 codes -- "Debris extractors stuck" reads "Brushes need
  cleaning", "Charging error" for 102 "Battery not charging". An
  automation that compares the text: compare the code instead
  (`error_code` on the vacuum, or *Error – Last code*). On a Prime robot
  twelve codes change, and the Clean Base codes 450-509 no longer have a
  text there. `classic_label_unconfirmed` on the Prime error sensor is
  gone. The list is in the
  [4.5.0 notes](../release-notes/v4.5.0.md#error-texts-from-the-robots-own-app).
- **Blueprints:** *Notifications*, *Vacuum then mop*, *Smart start on
  away* and *Demand clean alert* made automations Home Assistant refused
  to load. Re-import them (Blueprints → ⋮ → *Re-import blueprint*);
  existing automations then load with their inputs. *Exception
  notifications* was rewritten with new inputs: re-import it and set its
  automations up again.

---
## Older versions

Click a line to open its notes.

<details>
<summary><b>4.4.x</b> — 5 versions with notes (4.4.0 to 4.4.4)</summary>

## v4.4.4 — from v4.4.3

**A new button, *Skip current room***, on Classic robots that offer
skipping. It does what `vacuum.send_command` with `command: skip` has
done since 4.3.7 and can be pressed only while the robot cleans. Nothing
to change; hide it if you don't want it.

**A Combo j7+ or j9+ set up cloud-only moves to the local connection**
with one *Reconfigure*: enter its IP address, leave the password empty
(it comes from your iRobot account). The entry and its settings stay;
the old cloud-only entities stay behind as unavailable, remove them from
the device page. Robots added from now on take the local path directly.

**Adding a robot from an account that lists none now says why.** Until
4.4.3 the setup ended with "every robot is already configured", also
when nothing was. It now says whether the robot is registered to
another iRobot account, or that the account returned no robots. Needs
roombapy-prime 0.7.1, which Home Assistant installs with this version.

## v4.4.3 — from v4.4.2

**The *Cleaning mode* selector now actually reaches the robot**: the
Start button, and room or zone cleaning that names no mode of its own.
Until now the selector was never read. If you set it once and forgot
it, check what it shows before the next run, especially on a robot that
mops. Nothing else to change.

## v4.4.2 — from v4.4.1

**The Start button now uses the *Cleaning mode* selector** on a robot
that can mop. Until 4.4.1 a plain start cleaned in the robot's own
setting from the iRobot app. If you relied on that, set the selector to
the mode you want before starting. A vacuum-only robot starts as before.

**Prime: a start the robot's pad fault rules out is refused** with the
reason (for example mopping with the pad plate missing). Docking and the
dock controls are never held back.

**Classic mopping robots with "Vacuum and mop" selected** now get the
value Classic takes for it. Nothing to change.

**Two map settings have clearer names.** *Turn of the live path* is now
*Align the path with the rooms*, and *Map rotation* is *Rotate the map
picture*. Their values are kept. If the cleaning path lies beside its
rooms, or room tracking names the wrong room, the first one is the
setting to change; the second only turns the whole picture.

**The path of the last mission is left out of the diagnostics** unless
debug logging is on for Roomba+ (the integration page, *Enable debug
logging*), because it shows the floor plan of your home.

## v4.4.1 — from v4.4.0

**Turn of the live path turns the path already drawn.** A path saved
before 4.4.1 stays as drawn until the next run replaces it.

**Map rotation, canvas size and millimetres per pixel apply as soon as
they are saved**, to the cleaning path and the coverage map as well; no
reload is needed any more.

**Battery capacity retention far above 100 % after a new battery?** Press
*Battery replaced* again (`button.<robot>_reset_battery`): since
4.4.1 that clears the old pack's baseline, and the next reading with the
pack charged to 95 % or more sets the new one.

## v4.4.0 — from v4.3.7

**A map turned in the iRobot app:** the live path is turned back by the
angles of the map the robot saved itself, so it lies on the rooms map
whether or not the robot has picked up your turn yet. If it lies turned
against the rooms map all the same, set *Turn of the live path* under
Configure → Connection settings.

**Error codes 130–134, 140/141 and 160–163 no longer have a text.** No
source documents them; their labels were made up. If an automation
compares the last error's description or action for one of these codes,
it now sees an empty string. The sensor still reports the code.

</details>

<details>
<summary><b>4.3.x</b> — 6 versions with notes (4.3.0 to 4.3.6)</summary>

## v4.3.6 — from v4.3.5

**Presence scheduling on a Prime robot starts working.** It failed at its
first pause or resume before, so it never changed anything. With it
switched on, your schedules are now switched off in the iRobot app while
somebody is home and back on once everyone has been away for the set
time; only the schedules Roomba+ switched off are switched back on.

## v4.3.4 — from v4.3.3

**A mission started with the robot's own button no longer carries the
rooms of the command before it.** An automation that read
`planned_room_order` or `mission_destination` during such a run got the
previous command's rooms; it now gets none, and `mission_scope` says
`whole_home`. Starts from Home Assistant, the iRobot app and schedules
are unchanged.

**A Classic robot that stops answering position requests mid-mission is
asked again** after a pause, if it has answered before. The live path
picks up again instead of stopping for the rest of the mission. Nothing
to do.

**A Smart Map turned in the iRobot app no longer turns the live path
with it.** If you set *Map rotation* to match a turn saved in the app,
the path now comes out turned once, like the rooms map; set the option
to how you want all three pictures to stand.

**Error texts come from roombapy-prime 0.6.0**, iRobot's current app
texts, with the library's own where the current app made one worse. An
automation that compares an error's description word for word may need
the new text.

**Delete `custom_components/roomba_plus/vendor_errors.py`** if you update
by copying files rather than through the Marketplace or HACS: 4.3.4 no longer has it, and
nothing reads it.

## v4.3.3 — from v4.3.2

**`clean_room` sends a room on another map to that map.** Room names
work as before; internally such a room's id now carries its map
(`<map>/<id>`). A request naming rooms from two maps is refused instead
of cleaning the second map's ids on the first.

**A "Name Smart Map Zones" notice on a robot with an iRobot account
goes away by itself** at the next start; it was raised when the account
had not answered yet.

**Mission history may get shorter once.** A 980 mission that ended in an
error could be stored twice, once by the robot and once from iRobot's
cloud. The cloud's copies are folded into the robot's records the first
time Home Assistant starts with 4.3.3, so mission counts and error
counts drop to what actually happened, and the robot's records gain the
area the cloud had for them. Nothing to do.

**Smart Map robots: the cleaning path, the coverage map and the rooms
map now show the floor the same way round.** The path requested from the
robot is drawn in the cloud map's frame, and the coverage map is no
longer mirrored (4.3.2 mirrored it by mistake). *Map rotation* now turns
the rooms map too. If you set a rotation in 4.3.2 to make one of these
pictures match, check it again: the same setting now turns all three
alike. A card placing points on the coverage map reads `mirror_x` from
`render_extent_mm`, which is false again on these robots.

## v4.3.2 — from v4.3.1

**900-series areas recompute once after the update** if they had frozen:
until now they only recomputed when the coverage map grew, so on a robot
whose coverage map had shrunk they stayed as first drawn. Areas without
a name that the coverage map no longer has disappear then; named and
hidden areas stay. Nothing to do. To start the areas over completely,
disable the integration, delete `roomba_plus_roomseg_<entry_id>`,
`roomba_plus_grid_<entry_id>` and `roomba_plus_outline_<entry_id>` under
`/config/.storage/`, and enable it again; areas reappear after three
missions started on the dock.

**Smart Map robots' cleaning path and coverage map are mirrored back**,
as the 900-series' were in 4.3.1: they were drawn flipped left to right.
A card placing points with `render_extent_mm` reads x from `x_max` when
`mirror_x` is true, now on these robots too.

**Map rotation** is a new option (Configure → Settings). The default, 0°,
draws as before. A card that places points on the coverage map with
`render_extent_mm` should apply its new `quarter_turns` (see FEATURES).

**Adding a robot of a model Roomba+ does not know** now sets it up as
Prime from the iRobot account, instead of asking for a local IP. Robots
already set up are not touched.

**j-series parts:** the filter, side brush and main brushes now get
iRobot's remaining hours and their reset is sent to iRobot.

**Maintenance intervals follow the robot's series** where none was set
or learned and iRobot's counter gives none (FEATURES has the table).
Until now every robot used 60 h filter, 200 h main brushes, 150 h side
brush, 30 h bag. Remaining hours move accordingly — on a 900 the main
brushes drop to 150 h, on an i or j they rise to 312 h. An interval you
set, one learned from your own replacements, and iRobot's own counter
are unchanged.

**Cleaning reminders are new and off.** Configure → Settings →
*Cleaning reminders* adds a sensor *Next cleaning due*, "cleaned"
buttons and cleaning items in the to-do list. They count from the moment
you switch them on, so the first ones fall due a week later. For homes
with pets: *Pets in the household* in the same form.

**The Classic maintenance list is rebuilt** (if you switched it on):
an item per part, cleaning items with the reminders on, translated, and items not due appear as done with their
date. An automation keyed on `filter_maintenance` or
`brush_maintenance` still finds them; `brush_maintenance` reads
"Replace the main brushes" now, which is what ticking it always did.

## v4.3.1 — from v4.3.0

**A 900-series' maps turn the right way round.** The cleaning path, the
coverage map and the areas in *Rooms & zones* were mirror images of the
floor and are now drawn mirrored back. Nothing to do, and nothing stored
changes: area numbers and names, and every position in millimetres,
stay as they were. A card that places points on the coverage map with
`render_extent_mm` reads x from `x_max` on a 900-series now (see
FEATURES). Smart Map robots are drawn as before.

**A part reset that showed the robot's lifetime** (for example 1556 h
remaining and as `max_hours`) corrects itself; nothing to press again.

**Hiding an area** (Configure → *Zone management*) now also keeps it out
of the rooms a mission records, and **areas sharing a name** are listed
once.

**A 900-series learns only from missions that started on the dock.** A
mission started elsewhere is still drawn, but no longer added to the
coverage grid, the areas or the doors. Areas already made from such a
mission stay until you hide them (Configure → *Zone management*); cells
nothing visits again fade out after about a dozen missions.

**Fewer missions in the history, possibly.** A "mission" of under half a
minute that cleaned nothing is no longer recorded. Ones already stored
stay. A mission stored twice under two ids (same start and end within
two minutes) is folded into one when Home Assistant starts; a 900-series'
recharge segments are not touched.

## v4.3.0 — from v4.2.x

Everything in the 4.2.x notes below applies: 4.3.0 carries every fix
through 4.2.22, the last 4.2 release. On top of them:

**One login per iRobot account.** Robots on the same account share one
cloud login instead of logging in one by one, at start and on every
renewal. Prime robots renew their live connection through it too
(roombapy-prime 0.5, installed with the update). Nothing to configure.

**A password change is entered once.** When one robot gets the new
password, every robot with the same account address and the same old
password takes it and restarts; their own prompts go away.

**Setting up more robots of an account:** after the first, the others
appear under *Discovered*. *Set up with my iRobot account* is the
recommended way to add a robot; a Classic robot connecting locally still
needs its network address, found or asked for.

**Cloud errors say what to do, in your language.** A locked account in
particular now says so. Do not re-enter the password then; wait about
ten minutes.

**The mission archive pages back once after the update,** in the
background, one page every two seconds, up to 800 missions. Lifetime
figures and statistics can change once when it finishes.

**A live cleaning path for Classic robots that report no position.**
An i7 or S9+ on lewis, or a Braava jet m6: Roomba+ now asks the robot
where it is while it cleans, about once a second, and draws the path live instead of showing
the last finished mission from the cloud. An i3 on daredevil has not
answered (2,875 requests over a whole run, @AlakazipLabs); a j-series
has not been tried. Both get the option and stop asking on their own
after three unanswered requests per mission. The option also needs the map switched on. On by
default for these robots; Configure → *Connection settings* → *Ask the
robot for its position*. The option does not appear for a 900-series,
which reports its position itself. While the map shows such a path it
carries no `calibration_points` or `rooms` (`position_source: request`
instead), and the path is not added to the coverage heatmap: whether it
lines up with the cloud map has not been checked yet.

**A part that read 0 straight after its reset: press the reset once
more.** On robots that keep their running hours in `runtimeStats`
(seen on a j7+ and a j9+, @msva17), the filter, brush, side brush and
bag resets recorded 0 hours, so the part read as used up the moment it
was reset, and *Maintenance due* never came on. 4.3.0 reads the same
hours the sensors do, but a reset already stored at 0 stays until the
next one.

**Importing rooms from roomba_rest980 takes rooms only, and only the
current map's.** It also took clean zones, which could overwrite a
room with the same number, and filed a second floor's rooms under the
current map. Names already imported stay; check *Rooms & zones* if a
room carries a zone's name.

**Prime: closing means closed.** Unloading the integration or stopping
Home Assistant now ends a Prime robot's cloud connection for good.
Before, a hidden connection could stay behind and compete with the next
one.

</details>

<details>
<summary><b>4.2.x</b> — 29 versions with notes (4.2.0 to 4.2.21)</summary>

## v4.2.21 — from v4.2.20

**Nothing to do.** On a Prime robot the per-room values fill in at the
first mission-history sync after the update, for every mission the
iRobot history still lists.

**Room times move a little.** *Last cleaned – room* and *Room cleaning
history* now show when the robot finished each room rather than when the
whole mission ended, so a room cleaned first in a long mission reads
earlier than before. An automation comparing these times against a
fixed hour may need a look. On Classic, *Last cleaned – room* may jump
forward: it showed the oldest clean still in the history until now.

## v4.2.20 — from v4.2.19

**Nothing to do.** New attributes only:
- the tracker's `map_x_mm`/`map_y_mm`, the robot's position in the
  maps' frame (`x_mm`/`y_mm` are unchanged);
- `region_id` on each entry of the map's `rooms`;
- `segment_type` on the Prime *Select room or zone*.

**A room you renamed in *Zone management* now has that name on the map
attribute too.** If you regenerate a xiaomi-vacuum-map-card room
configuration, its ids follow the new names. An existing configuration
keeps working: `clean_room` still accepts the original name.

## v4.2.19 — from v4.2.18

**Configure → Rooms & zones asks less, and shows the map.**
- **With an iRobot account,** it asks only for rooms on the robot's map
  that have no name anywhere. Usually that is none.
- **Without an account,** it explains that it can only know the rooms by
  number, instead of showing a form.
- **The fields start empty.** They used to be pre-filled with
  "Zone 21". Names you saved before are kept.

**The REST API reports version 2** (`X-Roomba-Plus-Api-Version`). Only
`format=hazards` changed:
- Obstacles and keep-out zones from the map are in dock-relative
  millimetres once the map is aligned, like the stuck pins. They used to
  be in the map's own units.
- Every pin has a `space` field, `pose` or `umf`. Place only pins where
  it says `pose`.
- `bearing_deg` and `distance_mm` are `null` on a `umf` pin.

**New entities, nothing to do:**
- `event.<robot>_mission_completed`, `event.<robot>_room_completed`, and
  on Classic `event.<robot>_stuck`;
- on Prime, *Rooms overdue* and *Room cleaning history*, which never
  appeared before.

**`roomba_plus_mission_completed` on Prime carries the full payload,**
with `stuck_count` always `null`. Automations that read only
`entry_id` are unaffected. Both generations add `mission_id` and
`missions_added`.

**The *Clean zone (Smart Map)* button sends a clean zone as a zone.**
Before, a zone went out as a room with the zone's number, and the robot
cleaned whatever room had that number, or nothing. If an automation
pressed it for a zone and you worked around the result, check it.

## v4.2.18 — from v4.2.17

**Switching the maintenance list on works without a restart.** In 4.2.17
it failed the reload; a restart had already set that right.

**Room names on the Classic rooms map are off by default,** as they
always were; the feature guide had said otherwise. Switch them on under
Configure → Map → *Draw room names on the map image*.

## v4.2.17 — from v4.2.16

**The maintenance to-do list is opt-in on Classic robots too.** Switch
it on under Configure → Connection settings → *Show maintenance as a
to-do list*. Left-over `unavailable` to-do entities from before it
became opt-in are removed at start; a dashboard card that points at one
shows *Entity not found* until the list is switched on.

## v4.2.16 — from v4.2.15

**Cleaned rooms are listed in the order they were cleaned.** They were
listed last room first: the vacuum's `last_cleaned_rooms`, the REST
mission list and the export. A template that took the first entry as
the first room cleaned got the last one; it now gets the first.

## v4.2.15 — from v4.2.14

**No carpet boost control on robots that do not declare it.** The
*Carpet boost* select, the *Setting – Carpet boost* sensor and the
vacuum's fan speeds are removed on those robots; on them a change never
had an effect. An automation that set them reports the entity as
missing.

**A room counts as cleaned only above 10 % of its floor.** Room history
and overdue rooms can list a room fewer for missions that only reached
into it.

## v4.2.14 — from v4.2.13

**The rooms recorded for a mission follow the cloud's room events** once
they arrive, in the REST export and the diagnostics too. A mission can
therefore list fewer rooms than room tracking saw, for example a room
behind a closed door.

## v4.2.13 — from v4.2.12

**Missions can appear in the history after the fact.** A Classic robot
with a cloud account now records cloud missions that have no local
record, at the next cloud refresh. Missions lost since 4.2.11 come back
this way, so mission counts and statistics for the past days can go up
once after updating. They do not fire the *mission completed* event.

**A room the robot only reached is no longer recorded as cleaned.** The
last room of a mission counts only if the robot cleaned there. Room
history and overdue rooms can therefore list one room fewer than before
for missions that ended early.

## v4.2.12 — from v4.2.11

**Mission elapsed time reads *Unknown* on the dock.** It kept a number
between missions that was the time since the last mission started, not
how long it ran. An automation or card that read it after a mission
ends should use **Missions – Last duration** instead.

**Mission start and elapsed time stay filled during a mid-mission
recharge.** Mission start used to read *Unknown* while the robot topped
up on the dock. An automation that treated that as "mission over" should
use the **Mission active** binary sensor, which has always stayed on
through a recharge.

## v4.2.11 — from v4.2.10

### Config entries on schema versions 4 to 10 could not be migrated

**If your Roomba+ stopped loading at some point and you never worked
out why, this may have been it.** An entry on one of those versions —
from the v2.1.x series — matched no migration step, never advanced, and
Home Assistant refuses to load an entry it cannot bring up to date. No
error named the cause.

Seven per-entity migration steps were collapsed into a single version
jump some releases ago. The jump's own condition was correct; it was
nested one level too deep, inside the branch for version 3 alone. An
entry on 3 worked. Everything from 4 to 10 fell through.

Nothing is needed from you: the next start migrates the entry and it
loads. A test now walks every version from 1 to the current one and
asserts each arrives — the guard that was there before searched the
source for the condition's text, found it, and could not see which
branch it sat in.

### Fifteen entities report *Unknown* rather than *Unavailable*

**Fifteen entities no longer go *Unavailable* when they simply have
nothing to report.** They read *Unknown* instead, and two are no longer
created at all on robots that cannot supply them.

Alongside **Mission start** and **Mission elapsed time**, this covers
the last-mission sensors (result, duration, area), the error sensors
(code, time, zone), problem zone, consecutive mission anomalies,
estimated battery end-of-life, lifetime completion rate, and the three
maintenance "last cleaned" timestamps.

In Home Assistant, *Unavailable* means the device cannot be reached.
*Unknown* means it is fine and has no value right now — which is what a
docked robot that has never errored, or a fresh install with no mission
history, actually is. Tools that list broken entities, such as Orphan
Entity Cleaner, stop flagging these.

**Battery cycle count** and **Battery age** now disappear entirely on
robots that do not report the underlying data, instead of existing
permanently unavailable. If your robot never populated them, they will
vanish from the entity list — nothing was lost; they never had a value.

**Nothing about the values changes.** Nothing is retained that was not
retained before, and no sensor reports something it did not report
before — only the state it shows while empty is different.

**If you have an automation or template that tests any of these sensors
for being unavailable, update it.** A condition written as
`is_state('sensor.roomba_mission_elapsed_time', 'unavailable')` will no
longer fire; test for `unknown`, or better, check the robot's activity
directly. Anything that tests `has_value()` or compares the numeric
state keeps working unchanged.

Looking for the **completed** mission's figures? Those live in
**Missions – Last** (when it started) and **Missions – Last duration**
(how long it took), and they keep their values until the next mission.

### Room history counts a room the robot cleaned in, even if it did not finish

On a robot with a cloud account, room history is built from iRobot's own
mission record. Until now a room counted only when its pass *finished*.
A room the robot cleaned but did not finish — cut short by a recharge, a
time limit, or the end of the mission — was left out, while the iRobot app
showed it cleaned (@Thonno: the Kitchen, first of four rooms, missing).

It now counts whenever the robot cleaned floor there. **One consequence:**
if you stop a mission part-way through a room, that room's *last cleaned*
time moves to that mission. Room *coverage* is unchanged — it still counts
only finished passes, as does everything that decides when a mission has
ended.

### Live state goes *Unavailable* when the robot cannot be reached

**If the local connection stays down for more than a minute, the entities
that describe what the robot is doing right now become *Unavailable*** —
the vacuum, phase, readiness, battery, signal strength, position, mission
progress and the running mission's times. Until now they kept their last
value indefinitely: a robot with a flat battery read "cleaning, 99 %" for
hours (@mdarocha).

History, counters, settings and the last mission keep their values, since
they are still true while the robot is away. **Connected** and **MQTT
stale** stay available — they are how you see the outage. Cloud-connected
Prime robots are not affected.

The minute of grace rides out a Wi-Fi blip: the robot reconnects on its
own, and nothing flickers.

**If an automation reacts to the vacuum's state,** decide what it should
do when that state is `unavailable` — it will now see it whenever the
robot is out of reach.

### Side brush and Clean Base bag reset buttons on local robots

These two existed only when iRobot's cloud reported the part, and
Classic robots never receive that data — a fully working cloud
connection still returns no consumable list for them. So a locally
operated robot had no way to reset those counters at all, and the
maintenance sensor stayed overdue for good after a replacement.

They now appear for any robot that has the parts: a Braava still gets
no side-brush button, a robot without a Clean Base still gets no bag
button. **If you did not have these two before, they will show up as
new entities.** Pressing one records the replacement locally and then
reports it to iRobot if there is a cloud connection — the order the
filter and main-brush buttons have always used, so a cloud outage no
longer costs you the reset.

### Under the hood

Nothing to do for any of these; listed because they change behaviour
you could otherwise notice.

- **Background work is now owned by the config entry.** Forty-two places
  scheduled tasks on Home Assistant itself, which meant they kept
  running after a reload — including statistics backfills writing to
  stores that were being closed. They are cancelled on unload now, and
  their exceptions reach the log: twenty-one of them used a bridge that
  swallowed errors completely, repair checks after every mission
  included
- **The four stores whose contents cannot be rebuilt** — maintenance
  history, mission history, mission timers, learned measurements — now
  record a payload version. Nothing changes today; it means a future
  format change is refused cleanly instead of misread. Existing files
  without the field are read as the current format, so nothing is lost
- **The REST endpoints send an `X-Roomba-Plus-Api-Version` header.**
  Deliberately useless today: the Lovelace card ships separately and
  cannot check a version that is not being sent, so this has to be out
  in the field first
- **The mission callback was restructured, with no change in behaviour.**
  It is the code that decides when a mission starts, which room the
  robot is in, and when a mission has really ended. Its state had lived
  in eighteen hidden variables and its logic in one 1,230-line function;
  it is now five named steps. Along the way the end-of-mission check and
  its own log line turned out to compute the same decision twice, in two
  slightly different ways that only agreed because of a rule enforced
  somewhere else — they now share one computation, so a log saying why
  a mission was not yet closed always describes what the code did.
  Checked by replaying a real three-room field mission through the old
  and new code: identical room changes, identical refusals, identical
  end

## v4.2.10 — from v4.2.9

One new sensor appears on its own: **Missions – Last area**, the square
metres your robot covered on its last completed mission. It stays empty
until the next mission finishes, and on robots that report no area at
all (600-series) it stays empty for good.

**Room time estimates settle from here.** Roomba+ measures how long each
room takes and now averages those measurements instead of keeping only
the most recent one, separately per cleaning mode. Anything measured
before this release counts as a single run, so the figures move for a
mission or two and then steady.

## v4.2.9 — from v4.2.8

Nothing to do.

**If your remaining-time estimate dropped to zero mid-mission**, that is
this release. It showed up on robots whose measured room times are
shorter than the estimate they replaced.

**If you saw "Two Roomba integrations installed" with only one
visible**, that notice was counting entries that never load — an ignored
discovery or a disabled entry. It will not reappear.

## v4.2.8 — from v4.2.7

Nothing to do.

**If your room display moved but the percentage stayed at 0%**, that is
this release. It affected any robot that cleans a room faster than its
estimate.

## v4.2.7 — from v4.2.6

Nothing to do.

**If your room display started working in 4.2.6 but every mission still
began with no time estimates**, that is this release. The measurements
4.2.6 was keeping are now read back.

**`last_cleaned_rooms` on a locally connected robot** was showing the
rooms of whichever mission last resolved successfully — often a much
older one. It now lists the rooms the robot actually worked in.

## v4.2.6 — from v4.2.5

Nothing to do.

**If your room display never moved past the first room**, that is the
one this release repairs. The first mission after upgrading also gives
your robot a real time for each room it finishes, so the second one
tracks better than the first.

## v4.2.5 — from v4.2.4

Nothing to do.

**If your robot has more than one map**, zones now follow the robot the
way rooms already did in 4.2.4. Picking a map explicitly in the Map
entity applies to both.

**Four new buttons** appear on every robot: mop pad replaced, wheels
cleaned, charging contacts cleaned, bin cleaned. These were documented
as actions in earlier versions and never actually existed, so any
automation calling `roomba_plus.reset_pad`, `reset_wheel_cleaning`,
`reset_contact_cleaning` or `reset_bin_cleaning` has been failing with
"service not found" — press the button or call `button.press` instead.
The same applies to `reset_filter`, `reset_brush` and `reset_battery`,
whose buttons already existed. In 4.6 all seven are registered as
actions as well, next to the buttons, and both work.

**`room_passes` takes more per room.** Alongside `two_pass`, each entry
now accepts `cleaning_mode`, `smart_scrub` and `pad_wetness`. Existing
`room_passes` blocks keep working unchanged.

## v4.2.4 — from v4.2.3

Nothing to do.

**If the live room display never moved for you**, this is the release
that addresses it. It now follows the robot's own report that it
finished a room and drove away, rather than waiting for a time estimate
to agree.

## v4.2.3 — from v4.2.2

Nothing to do.

**If cleaning a room on a second map still failed after 4.2.2**, your
robot was holding the bad value rather than us sending it. This clears
it — or one cleaning started from the iRobot app on that map clears it
immediately, on any version.

## v4.2.2 — from v4.2.1

Nothing to do.

**If your robot has more than one map** and cleaning rooms on the
second one used to fail with a localisation error, that is fixed.

## v4.2.1 — from v4.2.0

Nothing to do.

## v4.2.0 — from any 4.1.x

Nothing to reconfigure. Every fix from 4.1.1 through 4.1.8 is included,
and the 4.1 line has ended.

**Check automations that read the readiness sensor.** Its state used to
be English text (`Ready`, `Off dock`) and is now a key your language
translates for display (`ready`, `off_dock`). A comparison against
`"Ready"` stops matching, and it stops silently.

**If a cleaning mode you used to select has disappeared**, your robot
cannot perform it — the selection was being quietly ignored before.

**If you are on 4.1.2 or earlier**, cleaning passes and suction level
never worked on i7/s9/j7-class robots. They do now; you may want to set
them again.

## v4.2.0b7 — from v4.2.0b6

**The readiness sensor changes its values — check your automations.**
It used to report English text as its state: `Ready`, `Off dock`. It now
reports a key your language file translates: `ready`, `off_dock`.

An automation comparing the state to `"Ready"` stops matching, and it
stops silently. Compare to `"ready"` instead.

Otherwise the same fixes as 4.1.8.

## v4.2.0b6 — from v4.2.0b5

Nothing to do. Same changes as 4.1.7 — see those notes.

## v4.2.0b5 — from v4.2.0b4

Nothing to do. Three fixes, also in 4.1.6 — see those notes.

## v4.2.0b4 — from v4.2.0b3

**Take this one.** b3 stopped every entity from loading on Home
Assistant 2026.x. If your robots disappeared after updating to b3, this
restores them; nothing needs reconfiguring.

## v4.2.0b3 — from v4.2.0b2

A straight update, and a worthwhile one for anyone with more than one
map: rooms on every floor can now be mapped to Home Assistant areas on
both generations, and a stored mapping that quietly stopped working
should work again.

**If you built an automation around `robot_lifted`**, it still reads
exactly the same. The same value now also appears as `pick_events`,
which is what it actually measures — the old key is not going away
without notice.

## v4.2.0b2 — from v4.2.0b1

A straight update. Four field fixes and one that needed a library
release; see the release notes.

**Cleaning passes and suction actually work now** on i/s/j robots. They
never did: the firmware reads each pair as one value and dropped both
halves when they arrived separately, while reporting success. If you had
given up on those two controls, try them again.

## v4.2.0b1 — from v4.1.2

**Two settings disappear from the options form, and one of them may change
how your robot behaves.**

Roomba+ now uses roombapy 2.x, which keeps one supervised connection and
reconnects on its own. It has no polling mode, so **Continuous connection**
and **Connection delay** no longer exist — offering them would offer a
choice nothing reads.

**If you had continuous connection turned OFF**, your robot now keeps a
persistent connection anyway. That is the behaviour the option's own
description recommended, and for almost everyone it is an improvement — but
it is a change to a setting you chose, so it is written to your log once on
startup. Nothing to do about it; there is no polling mode to go back to.

The stored values stay in your config entry, unread. No migration runs, and
downgrading to 4.1.0 restores the form with your old values intact.

**Everything else should be identical.** Every command to a Classic robot
now travels a different route internally — 46 call sites moved from a worker
thread to the event loop — and no part of that has met real hardware yet. If
something that worked in 4.1.0 does not work here, that is the bug this beta
exists to find.

**Also:** the tested Home Assistant minimum is now genuinely 2025.5 (Python
3.13.2+), which is what the manifest has claimed since 4.0. CI had been
testing 2025.1.4 on Python 3.12 — a combination no installation can be in.

</details>

<details>
<summary><b>4.1.x</b> — 2 versions with notes (4.1.0 to 4.1.4)</summary>

## v4.1.4 — from v4.1.x

Nothing to do. Four field fixes; see the 4.1.2 release notes. Several
were silent failures, so an automation written to work around one may
behave differently now.

## v4.1.0 — from v4.0.x

Nothing to do. Four silent bugs fixed and two new entities added; see the
release notes.

**One thing worth checking if you built around a bug**: schedules created
from the calendar did nothing on i/s/j robots, `clean_zone` sent zones as
rooms, the zone button ignored selections from non-active maps, and
`clean_room` could not name rooms on other maps. An automation written to
work around any of those may behave differently now that they work.

</details>

<details>
<summary><b>4.0.x</b> — 1 version with notes (4.0.0 to 4.0.0)</summary>

## v4.0.0 (alpha) — from any v3.x

**No migration step, and no entity ids change.** The v4 line adds support for
Prime-generation robots (Roomba Max, Combo 400-series) and carries a number of
Classic fixes with it.

**One thing to do after upgrading:** the maintenance to-do list is now **opt-in**
on both generations. If you use it, switch it back on in the integration options
— it takes a place in the sidebar, and it should be asked for rather than
assumed.

**If you have several Prime robots:** expect **fewer** favorite buttons per
robot from v4.0.0a41 on. Favorites are an account-level list and every robot
was previously shown all of them; the ones that disappear belonged to a
different robot, and pressing them sent that robot's map regions to this one.

**Going back to v3.5.x** works for Classic robots and does not for Prime ones —
the stable line cannot connect to them at all.

---

### Upgrading to v3.4.0

No config entry migration — all persisted data is additive, existing stored
data loads unchanged.

**New entities appear automatically:** `calendar.{name}_schedule` and
`todo.{name}_maintenance` are created on every robot tier with no
configuration step. If your robot's cleaning schedule is currently empty,
the calendar will simply show no events until you set one — expected,
not a bug.

**`todo.*` due dates need history before they show a real date, not
`Unknown`** — expected, not a bug: the due date comes from the same
self-calibrated wear-rate estimate `sensor.*_filter_days_until_due`/
`*_brush_days_until_due` already use, which needs an established wear
rate (a handful of missions since the last reset, or since first setup)
before it can project a date. The to-do item itself still appears
immediately; only the due date is initially absent.

**If you're on i/s/j-series lewis firmware (22.52.10+) and the coverage
heatmap, stuck-hotspot markers, furniture-change, or layout-change alerts
have always stayed empty:** this release adds a cloud-data path that
should populate all of them going forward. Give it a few cloud refresh
cycles after updating — it depends on the (already-shipped, silent) map
alignment bootstrap having completed first, which itself typically needs
a handful of missions. Stuck-hotspot detection specifically also depends
on iRobot's cloud data containing real stuck-event records for your
robot, which — unlike the other three — hasn't been field-confirmed to
populate on lewis firmware yet; if it stays empty while the heatmap and
layout-change detection do populate, that's the known open question, not
something to troubleshoot on your end.

---

### Upgrading to v3.3.0

No config entry migration — all persisted data is additive, existing stored
data loads unchanged.

**If `sensor.*_room_cleaning_history` or the `zone_coverage_health` REST
format always showed nothing for you, even on a long-running install:**
that was a real bug, now fixed. Both read a record field that only
*imported* mission histories ever populated; on a normally-running
installation it was silently always empty. Room names are now derived
directly from the mission timeline. No action needed — it starts working
on the very next mission.

New self-calibrating features need history before they show a real value
rather than `Unknown`/`insufficient_data` — expected, not a bug:

- `sensor.*_rooms_overdue`: needs at least one recorded cleaning per room
  to judge overdue status; the `suggested_interval_days` attribute needs
  two sufficiently-spaced cleanings of a room before it appears
- `roomba_plus.auto_clean_dirty_rooms`: rooms need 10+ recorded cleanings
  before their dirt index is trusted — falls back to a whole-house clean
  until then, not an error
- Dirt ↔ sensor correlation (opt-in): needs 30 paired missions before a
  correlation value appears, per entity you configured

**Mission maps (`.../missions/{id}/map.json` / `.../map.png`)** require a
mission recorded on v3.3.0 or later (the `pmaps_info` field is cloud-merged
going forward, not backfilled into older records) — older missions return
404 until enough new ones accumulate. Mission maps are field-confirmed on
both Braava jet m6 (sapphire firmware family) and i-series lewis firmware
(July 2026, Thonno, i7) — see [Feature reference](FEATURES.md#mission-history--room-intelligence)
if you still get a 404 mentioning "no coverage layer" on another model.

---

### Upgrading to v3.0.0

Two automatic migration steps run on first load (config entry 22 → 24):

**Migration v22→v23 — FavoriteButton entity_id stabilisation.** Existing favorite buttons are renamed from their old user-name-based entity_ids (e.g. `button.roomba_monday_morning`) to the canonical `button.{device}_fav_{id}` form. New favorites registered after this version receive the canonical form automatically. No action required — the migration is fully automatic.

**Migration v23→v24 — Permanently unavailable sensors disabled.** Five sensors that are unavailable by design on most robots (`battery_age_days`, `battery_cycle_count_bms`, `bin_last_cleaned`, `contact_last_cleaned`, `wheel_last_cleaned`) are automatically disabled in the entity registry. On i/s-series robots where BMS data is available, re-enable `battery_age_days` and `battery_cycle_count_bms` in Settings → Entities if needed.

**Deprecated sensors:** If you had manually re-enabled any of the 13 deprecated sensors removed in this release, switch to the consolidated replacement listed in the release notes. HA removes the stale entity registry entries automatically on first load.

### Upgrading to v3.1.0

No config entry migration — the persisted schema is unchanged. New self-calibrating sensors (`relocalisation_rate`, the hardened `estimated_battery_eol`, and the redesigned `map_drift_detected`) need 10–20 missions of history before they show a value rather than `Unknown`/`None` — that's expected, not a bug. They're learning your specific robot's normal behaviour rather than using a generic threshold.

`FAN_SPEED_AUTOMATIC`/`ECO`/`PERFORMANCE` changed from `Automatic`/`Eco`/`Performance` to lowercase (`automatic`/`eco`/`performance`) for Home Assistant compliance. Existing automations using the old Capital-Case values continue to work unchanged — both `select.select_option` and `vacuum.set_fan_speed` accept either form.

`mop_clean_mode`, `mop_tank_status`, and `mop_ars_behavior` sensor states changed similarly — e.g. `"Dirty Pause + Dry"` → `"dirty_pause_dry"`. Update any automation that checks these sensors' raw `state` value with the old Capital-Case text.

### Upgrading to v3.2.0

No config entry migration — all persisted data is additive, existing stored data loads unchanged. Several new self-calibrating features need a stretch of mission history before they show a real value rather than `Unknown`/`insufficient_data`, learning your specific robot's own normal behaviour rather than using a fixed threshold — expected, not a bug:

- `sensor.*_health_score_trend`: 44 days of recorded health-score history — watch it count down via the `days_until_ready` attribute
- `binary_sensor.*_layout_change_detected`: 23 missions of coverage history per grid cell — `cells_tracked` and `missions_until_first_ready` are shown from the start, even before any candidate is found, so "still learning" no longer looks the same as "nothing to report"
- Room accessibility scores, stuck hotspot clusters, cleaning cadence health: a handful of missions with the relevant signal (stuck events, room-tagged cleans) before a meaningful score/status appears

### Upgrading to v3.2.1

Config entry migration (24 → 25): if your current-room `device_tracker` entity was never visible, it's re-enabled automatically on upgrade — this was a real bug (root-caused in v2.10.3, but the fix only applied to newly-created entities, never to ones already registered as disabled on an existing install).

**Coordinate-system fix, EPHEMERAL-tier (900-series) only — a genuine discontinuity, not silent:** a confirmed axis-convention bug in live-map/room-detection pose handling has been corrected. This changes how X/Y map to real-world directions for all data recorded from this update onward — GridStore, room detection, and outline data accumulated *before* this update will not spatially line up with data recorded *after* it. If your room map looks scrambled right after upgrading, this is why. There is currently no dedicated action to reset just the spatial/room data (removing and re-adding the integration does **not** clear it either — Home Assistant doesn't delete a removed integration's storage files automatically); the practical effect will fade out on its own as new missions' data outweighs the old, though a proper reset option is worth adding — feedback welcome. Also improved in this release: room-recognition data is no longer discarded after a stuck event — it's corrected against the dock position once the robot returns, instead of being thrown away for the rest of the mission.

</details>

---

[Documentation home](README.md) · [Troubleshooting](TROUBLESHOOTING.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
