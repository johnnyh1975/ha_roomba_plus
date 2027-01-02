[Roomba+](../README.md) › [Documentation](README.md) › Upgrade Notes

# Roomba+ — Upgrade Notes

What changes for you when you update, version by version. Only versions with
something to do, a change you will notice, or a sensor that needs time to learn
are listed; most releases need nothing beyond updating.

**Coming from:**

| Your version | Read |
|---|---|
| 4.9.4 | [5.0.0](#v500--from-v494) |
| 4.9.3 | [4.9.4](#v494--from-v493), then 5.0.0 |
| 4.9.2 | [4.9.3](#v493--from-v492), then 4.9.4 and 5.0.0 |
| 4.9.1 | [4.9.2](#v492--from-v491), then 4.9.3, 4.9.4 and 5.0.0 |
| 4.9.0 | [4.9.1](#v491--from-v490), then 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.8.x | [4.9.0](#v490--from-v48x), then 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.7.x | [4.8.0](#v480--from-v47x), then 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.6.13 | [4.7.0](#v470--from-v46x), then 4.8.0, 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.6.12 | [4.6.13](upgrading/4.6.md#v4613--from-v4612), then 4.7.0, 4.8.0, 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.6.11 | [4.6.12](upgrading/4.6.md#v4612--from-v4611), then 4.6.13, 4.7.0, 4.8.0, 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.6.10 | [4.6.11](upgrading/4.6.md#v4611--from-v4610), then 4.6.12, 4.6.13, 4.7.0, 4.8.0, 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.6.9 | [4.6.10](upgrading/4.6.md#v4610--from-v469), then 4.6.11 to 4.6.13, 4.7.0, 4.8.0, 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.6.8 | [4.6.9](upgrading/4.6.md#v469--from-v468), then 4.6.10 to 4.6.13, 4.7.0, 4.8.0, 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.6.7 | [4.6.8](upgrading/4.6.md#v468--from-v467), then 4.6.9 to 4.6.13, 4.7.0, 4.8.0, 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.6.6 | [4.6.7](upgrading/4.6.md#v467--from-v466), then 4.6.8 to 4.6.13, 4.7.0, 4.8.0, 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.6.5 | [4.6.6](upgrading/4.6.md#v466--from-v465), then 4.6.7 to 4.6.13, 4.7.0, 4.8.0, 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.6.4 | [4.6.5](upgrading/4.6.md#v465--from-v464), then 4.6.6 to 4.6.13, 4.7.0, 4.8.0, 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.6.3 | [4.6.4](upgrading/4.6.md#v464--from-v463), then 4.6.5 to 4.6.13, 4.7.0, 4.8.0, 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.6.2 | [4.6.3](upgrading/4.6.md#v463--from-v462), then 4.6.4 to 4.6.13, 4.7.0, 4.8.0, 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.6.1 | [4.6.2](upgrading/4.6.md#v462--from-v461), then 4.6.3 to 4.6.13, 4.7.0, 4.8.0, 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.6.0 | [4.6.1](upgrading/4.6.md#v461--from-v460), then 4.6.2 to 4.6.13, 4.7.0, 4.8.0, 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.5.x | [4.6.0](upgrading/4.6.md#v460--from-v45x), then 4.6.1 to 4.6.13, 4.7.0, 4.8.0, 4.9.0, 4.9.1, 4.9.2, 4.9.3, 4.9.4 and 5.0.0 |
| 4.4.x or older | The notes of your line under [Older versions](#older-versions), then everything above them |

Release notes, with everything that changed in each version:
[GitHub Releases](https://github.com/johnnyh1975/ha_roomba_plus/releases).

---
## v5.0.0 — from v4.9.4

Roomba+ now plans cleanings the same way on every robot. Your schedules, entity ids and options stay as they are.

What to look at:

- **An automation that calls `create_schedule` on a Prime robot without `rooms`.** It now
  makes a schedule for the whole home, as on a Classic robot. Until 4.9.4 the new one took the rooms of
  another schedule. Name the rooms if you want those.
- **A calendar event on a Classic robot without a repeat rule** cleans once, on that date.
  Until 4.9.4 it repeated every week. Set it to repeat weekly for that. What the robot cannot keep, such as any single
  cleaning on a 900-series, [Home Assistant starts](guides/schedules.md#the-schedule-as-a-calendar) and has to be running then.
- **Renaming a Prime event in the calendar** to an ordinary title, such as "Morning", leaves its rooms alone
  and becomes the name of the schedule. The bare title "Cleaning" makes it the whole home.

What you may notice:

- **On Prime**, a schedule takes rooms without another one to start from, single rooms can have their own passes, and
  `replace_day` works. A schedule for one room can become one for the whole home and back, as long as the
  iRobot app has made one for the whole home.
- **On the i-, s- and j-series**, `frequency: once` cleans once within the next week, and robots that mop take `pad_wetness`.

---
## v4.9.4 — from v4.9.3

Your entity ids and options stay as they are, and going back to 4.9.3 works.

What to look at:

- **An automation on `roomba_plus_person_detected_during_clean`** runs in
  more cases. The event comes whenever the first person comes home while the
  robot cleans, whoever started it, and on Prime too. Until 4.9.3 it came on
  Classic only, and only right after Roomba+ had put its schedule hold back.
- **A template that reads `cleaned_area` or `cleaning_time`** of the vacuum:
  they have no value (`none`) while the robot does not report one, as on Prime
  and on several Smart Map robots. Until 4.9.3 they were 0 then. A calculation
  with them needs a default, for example `| float(0)`.

What you may notice:

- **Each robot's last cleaning is recorded**, so that you can send it when
  something went wrong: Configure → *Share the last cleaning*. The recording
  stays on your system and shows where the robot drove; the next one replaces
  it. Configure → Behavior → *Record the last cleaning* turns it off.
- **A Classic robot can sleep in its dock again.** If its lights stay on there, turn
  on Configure → Behavior → *Let the robot sleep in its dock*. It is off after the
  update, also if you had *Continuous connection* turned off before 4.2.
- **Home Assistant's areas can be cleaned without an iRobot account** on a
  Classic robot with a Smart Map, once its rooms have names under
  Configure → Rooms & zones. An area mapping from before works as it is.
- **"Smart Map saving" goes on** while the robot saves or loads its map.
  Until 4.9.3 it never did. A start in those seconds is refused with the
  reason; until now the robot dropped it without a word.
- **Status turns to "No contact" by itself** when a robot away from its dock
  has been silent for an hour. On its dock it no longer does, since a robot
  is silent there for hours with nothing wrong.
- **"Next likely clean window" moves on** when its time has passed. It
  stayed on the old time until the next mission.
- **The map of a 900-series robot** no longer gains floor beside the rooms
  when the robot was set down turned during a mission. Floor learned
  wrongly before fades with the next missions.
- **The first setup dialog and the messages of a busy dock** are in your
  language. A dialog that adds a robot has a list to tap instead of a
  drop-down.
- **Cleaning mode of a Braava jet** offers *Mop* only, and no longer modes the robot
  does not have. An automation that picks another one gets an error.
- **Add integration opens at once.** The network is searched only when you choose
  "Find a robot on my network"; before, everybody waited half a minute for it.
- **`vacuum.send_command` with a room name in `regions`** is refused with a message.
  It left the name out, and cleaned the other rooms only.

---
## v4.9.3 — from v4.9.2

Nothing to do. Your entity ids and options stay as they are, and going back
to 4.9.2 works.

What you may notice:

- **How dirty the rooms get is learned anew**, now for each map. With the
  history in your iRobot account that happens at the first start, otherwise
  over the next cleans. Until rooms qualify again, `auto_clean_dirty_rooms`
  cleans the whole home on a Classic robot. If an automation calls it, look
  at it after the update.
- **On Prime, `time_h` of the 30-day cleaning analytics drops**: it is the
  cleaning time now, without recharging and pauses. Start and end of a
  mission can be a few seconds earlier.
- **Starts that wait for a blocking sensor go now.** Before, waiting failed with
  an error, and on Prime a start for rooms was dropped.
- **An action for an entity that does not exist, or is not a Roomba+ vacuum, fails
  with a message.** Some actions did nothing in silence before.
- **Everyone away is noticed once per absence**, not again whenever a phone reports a
  new position. A schedule hold you set while away stays.
- **`clean_sequence` waits for the first robot to clean.** Called while that robot
  was at its dock, it could start the second one at once.
- **"Repeat last mission" also repeats a clean of the whole home**, and works after
  the robot was sent to its dock.
- **On a Classic robot the calendar changes only the event you change.** Moving a
  cleaning keeps its rooms, and another cleaning on the same day stays. A new event on
  a day that is taken no longer replaces what was there: i-, s- and j-series keep both,
  a 900-series refuses it. "Cleaning: Kitchen" cleans the kitchen, not the whole home.
- **`create_backup` and `restore_backup` are for administrators.** Another user gets
  an error; automations run them as before. A backup goes back only into the robot it
  was made from.
- **On Prime, `vacuum.start` resumes a paused mission** instead of ending it
  and starting over, as on Classic. For a new clean, call `vacuum.stop` first.
- **On Prime, the dock buttons are unavailable during a mission** (*Empty bin*,
  *Wash pad*, *Start pad drying*, *Stop pad drying*). An automation that
  presses one has to wait until the robot is done.
- **The last error in "Event counts (30 days)"** is the newest one with an
  error code. A failure without a code no longer hides the one before it.
- **"Missions – Last 30 days" can rise**: missions that got stuck and went on
  count as finished. The presence sensors, missions per charge and the
  accessibility scores can change too. With several maps, the accessibility
  scores use only the missions on the map shown.
- **`dirt_cause` of "Cleaning performance"** can say `floor_dirty` where it
  said `unknown`.
- **Backups of the mission history** (`format=export`) leave out empty fields
  instead of writing `null`. A script that reads a field by name needs a
  default.
- **After a rejected iRobot login** Roomba+ waits 15 minutes before it tries
  the same one again. A corrected password is tried at once.

New: on i-, s- and j-series robots a schedule can clean
[single rooms](guides/schedules.md#rooms-in-a-schedule), each with its own
passes and gentle mode, and `clean_room` takes gentle mode for each room.

## v4.9.2 — from v4.9.1

Your entity ids and options stay as they are.

What to do:

- **Make a backup of Home Assistant before you update**, if you have a
  Classic robot with an iRobot account: Settings → System → Backups. The
  update corrects missions already stored, for good. Where iRobot's cloud
  says a mission was cancelled, a stored `completed` becomes `cancelled`, and
  going back to an older version does not undo it. Only the backup does.
- **Give an automation on `Stopped` a `for:` of some seconds.**
  `device_tracker.<robot>` has this state now, and it can show for up to
  about two seconds while a robot docks.

What you may notice, on Classic robots:

- **A rejected iRobot login no longer stops the robot.** Home Assistant
  still asks for the new login, and the robot goes on over the local
  connection. An automation that watched for an unavailable robot to notice
  a rejected login no longer sees one.
- **New notices under Settings → System → Repairs**: when a robot that can
  keep a Smart Map has none, when it refuses three room cleans in a row
  because it does not know where it is, and when rooms have no name although
  an account is linked. Each goes by itself once its cause is gone.
- **`retry_missed_rooms` refuses a mission whose map is not known** on a
  robot with several maps, unless its rooms are all on only one of them.
  Until 4.9.1 it cleaned the rooms of those names on the active map.
- **`update_schedule` with `replace_day` keeps two cleanings on one day
  three hours apart** when it moves only the time. Until 4.9.1 the change
  was sent.
- **A robot without a saved map reloads once** after it reports its first
  one, when it has been on its dock for 15 minutes.
- **`device_tracker.<robot>` says `Stopped`** (in your language) when the
  mission is over and the robot is not on its dock; until 4.9.1 it said
  `Docked`. On Prime too.
- **A mission stopped before it was done is `cancelled`**, where the robot
  or iRobot's cloud counts it so. Until 4.9.1 it could be `completed`.
  Stored missions are corrected as far back as the cloud's history goes, so
  the completion rate and the streak can drop.
- **The 30-day cleaning analytics sensor has a value**, and the mission
  progress leaves out the time a robot was paused or stuck.
- **The trends for cleaning speed and dirt, and the health score, can
  change** if the robot had a break of more than a week: the first three
  cleans after it are left out now, not the three before it.
- **The last mission summary has its recharges, dirt events and
  evacuations**, a 0 included. Its attribute `cleaning_passes` is gone; it
  was always empty.

---
## v4.9.1 — from v4.9.0

Fixes, and a clearer setup for new robots. Your entity ids and options
stay as they are.

What to do:

- **Re-import the *Curated Notifications* blueprint** if you use it, for
  the new texts of *Robot stuck* and *Map changed*: Settings →
  Automations & scenes → Blueprints → *Re-import blueprint*.
- **Check the area mapping of a Prime robot that has two maps, or two rooms
  of the same name on one map**: vacuum entity → ⚙ Entity settings →
  *Map vacuum segments to areas*. Until 4.9.0 a room could carry the name
  of a room of the other map, and the second of two rooms of the same name
  was listed as a zone. It is listed as a room now, with its number, such as
  *Bathroom (13)*, and has to be mapped once more.

What you may notice:

- **`roomba_plus_stuck` comes more often on a Classic robot**, and so do
  the *Stuck* event entity, the device trigger and the notification: now
  also when the robot reports being stuck, where until 4.9.0 only a robot
  that went silent fired it. An automation that reads `minutes_stuck`
  must allow for `null`: a robot that reported being stuck was not silent.
- **The map retrain events come less often**, on Classic with an iRobot
  account: only when the map was changed in the iRobot app (rooms
  renamed, split or merged), not after each mission.
  `roomba_plus_map_retrain_started` and `_completed` fire one right after
  the other.
- **`roomba_plus_room_completed` comes less often on a Prime robot**, and so
  do the *Room completed* event entity and the device trigger: only for a
  room the robot reports as done, once it has left it. Until 4.9.0 it came
  for every room the robot left, also one that was skipped or in which it
  was stopped, twice for most rooms on a Roomba Mini, and not at all for the
  room the robot was in when Home Assistant restarted.
- **A filter or brush may be due at once** on an i7, i8, s9, e5, 600, 800,
  900 or Combo Essential with an iRobot account. These series follow
  iRobot's counter now, as the i3, i5 and j-series did before. If you
  replaced the part and never reset it, reset it in Home Assistant or in
  the iRobot app. A reset made in Home Assistant that is newer than
  iRobot's stays valid.
- **`update_schedule` keeps two cleanings on one day three hours apart** on
  an i-, s- or j-series robot. An automation that moves one closer to the
  other gets an error; until 4.9.0 the change was sent.
- **The sensor *Navigation – Landmark quality* is called *Navigation –
  Tracking quality***. Same entity id, same values: it never counted
  landmarks.
- **In Portuguese the device tracker says *A limpar*** instead of
  *Limpando*. An automation that compares this state needs the new text.

---
## v4.9.0 — from v4.8.x

Your entity ids and options stay as they are. Check an automation or a
calendar habit only if it creates Prime schedules with rooms (below), and
re-import two blueprints if you use them.

What to do:

- **Re-import the *Curated Notifications* and *Roomba then Braava*
  blueprints** if you use them. Both read the robot's device attribute
  `config_entries`, which Home Assistant 2026 reports as deprecated in the
  log and 2027.10 removes; from then on their automations would never
  match their robot, and stay silent. 4.9.0 ships both fixed, but a copy
  already in `blueprints/automation/roomba_plus/` is never replaced: open
  the blueprint under Settings → Automations & scenes → Blueprints and
  choose *Re-import blueprint*.

What you may notice:

- **Schedules can be changed from a script on every robot.**
  `create_schedule`, `update_schedule` and `delete_schedule` work on a
  Classic robot too: the robot is the target, and a schedule is named by
  its `schedule_id`, the weekday such as `mon` on a 900-series or older,
  the entry's days such as `mon-wed-fri` on an i-, s- or j-series. A
  Classic robot stores what its format can: one weekly cleaning per day,
  no rooms, no name. On Prime the switch stays the target, or the robot
  with the schedule's id. [Schedules](guides/schedules.md)
- **Prime: rooms given by id on another map are refused** by the
  schedule actions instead of being written as the room of that number on
  the schedule's map, and a schedule that cleans the whole home takes no
  rooms. A room given by name has no map and is taken on the schedule's
  map, as before.
- **Prime: a new schedule with rooms needs a schedule with rooms on that
  map to start from**, in the actions and in the calendar. 4.8 made a
  schedule for the whole home when the household had only such
  schedules; now the call is refused and says to create a schedule with
  rooms in the iRobot app first. A new schedule starts from one of the
  robot's own schedules where it has one, never from quiet hours, so it
  can carry other settings than in 4.8.
- **Prime, two robots in one iRobot home: each schedule is on its own
  robot.** Each robot carried a switch and calendar events for every
  schedule of the home, and *Next clean* counted them all. Once a
  schedule names the robot, another robot's schedules leave it: their
  switches are removed at the next schedule refresh and come back only
  on the robot they belong to, if it is set up in Roomba+. An automation
  that switched robot B's schedule through robot A's switch needs B's
  switch now. Schedules that name no robot stay on every robot.
- **Prime: another robot's schedule is not changed here.** Once a
  schedule names the robot, `update_schedule`, `delete_schedule` and the
  calendar refuse another robot's schedule; change it through its own
  robot or in the iRobot app.
- **Classic: *Next clean* is unknown while the schedule is held**, by
  presence-aware scheduling or the *Schedule hold* switch; its `held`
  attribute says so. An automation that reads *Next clean* gets
  `unknown` while someone is home with presence-aware scheduling on.
- **Prime: `pad_wetness` in `clean_room` and `clean_zone` is sent.** It
  was accepted and dropped. Now it reaches the robot for the rooms that
  mop, or the call is refused: on a robot without a wetness choice, with
  a level the robot does not have, when no room mops, or while the robot
  has not reported its levels. A script that passes `pad_wetness` to
  several robots may need it only for those that mop.
- **Classic: a change in the calendar waits for the robot**, up to 10
  seconds, and changes on one robot go one at a time. When the robot is
  not connected, the calendar says so instead of failing with a library
  error.
- **Classic: calendar events name rooms as the iRobot account does**,
  after an alias of your own: "Cleaning: Kitchen" where 4.8 showed
  "Cleaning: Zone 23", and rooms on robots whose schedules the app
  stores as text, which 4.8 showed as "Cleaning". An automation that
  matches an event's title may need the new one.
- **Time estimates include the time outside the rooms.** `plan_clean`'s
  `total_sec` and `end`, *Mission progress* and its remaining minutes add
  the robot's time for leaving the dock, driving and going home: three
  minutes until Roomba+ has learned it from your missions. A room with
  three runs of its own is estimated from them rather than from iRobot's
  figure. A script that compares `total_sec` with a fixed limit may need
  a few more minutes of room.
- **The schedule actions answer with the stored schedule.** With a
  response variable, `create_schedule` and `update_schedule` return the
  schedule as read back, with `confirmed`. The keys they returned before
  (`household_schedule_id`, `updated`) are still there.
- **Four sensors that repeat a control are named *Status – …***:
  *Status – Cleaning passes*, *Status – Carpet boost*, *Status – Suction
  level* and *Status – Cleaning mode*, so they no longer share a name with
  the select or switch beside them. Only the names change, not the ids; a
  name you gave an entity yourself stays.
- **Prime: suction level 1 is an option, and each robot offers its own
  levels.** The suction select and the vacuum's fan speed gain *Low*
  (option value `low`), the level the app's Light preset uses, and offer
  only the levels the robot has: 1 up to its `cap.suctionLvl`. The
  values `light`, `normal` and `deep` stay for levels 2, 3 and 4.
- **Prime: the pad wetness goes with the start, not into the robot's
  settings**, as the suction level since 4.8. A level picked on the pad
  wetness select goes with the next cleans started from Home Assistant,
  for the rooms that mop, until the robot starts again; without a pick
  the select shows the wetness of the robot's last start. It offers 1 up
  to the robot's levels, at most 3 (it offered 1 to 4 on every robot).
  The select also appears now on robots where it was missing once their
  settings had arrived. A wetness an earlier version wrote into the
  robot's settings stays there; the app does not show it.
- **Prime: a robot without a suction or wetness choice loses that
  select**: one with a single suction level, or a wetness count of 1. Its
  entity is removed from the registry at the next start.
- **Classic: a mission the robot ends on its battery is `cancelled`, not
  `completed`.** A robot that drives home to recharge and closes the
  mission there instead of cleaning on was not done; the result says
  `cancelled` with `ended_by: low_battery` beside it. An automation or a
  notification on `result == "completed"` no longer fires for such a
  mission, the *Clean streak* ends there, the mission result event has
  type `cancelled`, and the repeated-cancellation repair counts it. Check
  `ended_by` to tell it from a cancel by hand.
- **Prime: a room name two floors share carries its floor** in the
  *Select room or zone* options: "Hall (Upstairs)", "Hall (Ground)" (the
  map's id while the floors have no names). A `select.select_option` with
  the plain name of such a room fails; use the new option, or the room's
  id from the select's `segment_id` attribute. A name that occurs once is
  unchanged.
- **Classic: `get_rooms` lists the room select's rooms by its names**: a
  name given under Zone management first, then the iRobot app's, an
  unnamed room as "Zone N", hidden rooms left out. An automation that
  looks a room up in `get_rooms` by the app's name finds it under the name
  you gave it there. `clean_room` resolves the same names to the same rooms.
- **Classic: a mission that ended while Home Assistant was not running
  is recorded.** After a restart it closes when Home Assistant is back.
  Away for more than ten minutes, it ends at the last time Home Assistant
  saw it running, without `roomba_plus_mission_completed`, so an
  automation on that event does not run for it; with an iRobot account
  the cloud's end usually replaces it once the cloud has the mission.
- **Long-term statistics on Home Assistant 2025.5 to 2025.10.** The
  three `roomba_plus:` series (area cleaned, mission duration, missions
  completed) were never written there: the recorder rejected the import
  and logged an error. They are filled at the next start, up to 365 days
  back.
- **Classic: a clean zone with the number of a room keeps its own
  name.** A name or *hidden* set for the room under Zone management
  reached the zone of the same number too, which then appeared under the
  room's name or not at all. Such a zone now shows the name it has in
  the iRobot app; `clean_zone` takes that name, not the room's.
- **Prime: a mission in which the robot did not run counts no area.**
  The Roomba Mini repeats the area of the mission before in such a
  mission; it went into area cleaned today and the long-term statistics
  a second time. Missions recorded before keep their area.
- **Prime: emptying the bin from the app is no mission.** iRobot's
  history lists it as a mission of its own, and it counted as a
  completed cleaning of 0 minutes: in missions completed, the success
  rate, the averages and `roomba_plus_mission_completed`. It no longer
  does, and one recorded before leaves the mission history at the next
  sync.
- **Classic: a mission end reported twice is announced once.** A
  repeat of the end within two minutes was merged into the mission's
  record and fired `roomba_plus_mission_completed` a second time, so an
  automation on it ran twice.
- **Classic: setup waits longer for a slow robot.** It gave the
  connection 16 seconds, and a 980 that reports its name after 20 never
  set up and never loaded after a restart. Setup now waits up to 40
  seconds for the name; a robot that reports its state but no name in
  that time is added as *Roomba*.
- **Prime: *Bin present* only for a robot that reports it.** A robot
  whose state carries no `bin.present` had the sensor permanently
  `unknown`; it no longer gets it, as on Classic, and the same goes for
  *Robot water tank* without `tankPresent`. Both entities are removed
  from the registry at the next start. An automation or dashboard that
  used them on such a robot read nothing; remove it there. A part
  without the field (`"bin": {}`) reads `unknown`, not *off*.

---

## v4.8.0 — from v4.7.x

Your entity ids and options stay as they are. Check an automation or
script only if it sets the cleaning passes or compares one of the values
below.

What to do:

- **Passes select** (`select.<robot>_cleaning_passes`, Classic): its
  options are now `auto`, `one_pass` and `two_passes`, shown in your
  language. Automations or scripts that set `Auto`, `One pass` or `Two
  passes` must use the new values; a condition on its state compares
  them too. If you use the Roomba+ card, update it to 3.2.0 or later;
  3.1 and older set the old texts, and Home Assistant refuses them, so a
  room picked with ×1 or ×2 is not cleaned.

What you may notice:

- **Configure has a shorter menu.** *Connection settings* is split into
  *Map* and *Behavior*. The room and zone steps are under *Rooms & zones*,
  where naming the rooms is *Name rooms and zones*. Every option keeps its
  value.
- **Many entity names follow one pattern**, *Group – Name*: *Missions –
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
- **Actions take the robot as their target.** The action editor offers
  the robot, its device or its area, also a floor or a label; YAML with
  `entity_id` under `data` keeps working.
- **Maintenance on Prime has a done button per part.** The `reset_*`
  actions do what `roomba_plus.maintenance_done` does for an entry the
  maintenance list shows; on Prime that reset goes to iRobot, as the app
  sends it, and fails with a message when iRobot cannot be reached. An
  entry the list does not show (the bin, or the wheels and contacts with
  care reminders off) is reset as before. A Prime robot with two parts of
  one kind lists them by number; `reset_filter` and `reset_brush` then
  refuse and name them, so mark the part with its button or
  `maintenance_done`.
- **A Prime robot set up from 4.8 on gets the Classic ids** for 13 entities
  both generations have: `sensor.<robot>_phase` instead of `_prime_phase`,
  `calendar.<robot>_schedule` instead of `_prime_schedule` and so on
  ([the list](reference/entities.md)). A robot you have now keeps its ids.
  A Prime robot you remove and add again may come back with either: Home
  Assistant gives a removed entity its old id back for a while. Check
  automations that name a `_prime_` id after doing so.
- **New on Prime:** the 30-day analytics (cleaning performance, cleaning
  analytics, event counts, missions per charge, stuck events), the robot
  health score and its trend, room areas and accessibility, the dirt
  correlation (Configure → Behavior), *Status – Next clean* and *Repeat
  last mission* ([Prime](PRIME.md#what-prime-shares-with-classic)).
- **A rooms map on a 900 series** without the iRobot cloud:
  `image.<robot>_rooms_map` appears once the cleaning path draws straight
  walls.
- **A stuck pattern goes away** when the robot has not been stuck there
  for 180 days.
- **The Prime suction levels are called Medium, High and Maximum**, as in
  the app. The select's option values stay `light`, `normal` and `deep`.
- **The Prime suction level goes with the start, not into the robot's
  settings.** A level picked on the select or the vacuum's fan speed goes
  with the next cleans started from Home Assistant, per room, as the iRobot
  app sends it, until the robot starts again. Without a pick nothing is
  sent and each room keeps its own level from the app; the select then
  shows the level of the robot's last start.
  `sensor.<robot>_prime_suction_level` still shows the robot's stored
  setting ([Prime](PRIME.md)).
- **`sensor.<robot>_job_initiator`** says `google` for a start from Google
  Home (it said `none`) and has a new state, `matter`.
- **Errors whose app text only points to its guide say what to do.** For
  Classic errors 2, 36, 76, 278, 457, 502 and 1019 and Prime errors 44
  and 360 the description and action on the error sensors are now ours;
  the label, and with it the sensor's state, stays the app's.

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
## Older versions

The notes of earlier versions:

- <a id="v4613--from-v4612"></a><a id="v4612--from-v4611"></a><a id="v4611--from-v4610"></a><a id="v4610--from-v469"></a><a id="v469--from-v468"></a><a id="v468--from-v467"></a><a id="v467--from-v466"></a><a id="v466--from-v465"></a><a id="v465--from-v464"></a><a id="v464--from-v463"></a><a id="v463--from-v462"></a><a id="v462--from-v461"></a><a id="v461--from-v460"></a><a id="v460--from-v45x"></a>[4.6.x](upgrading/4.6.md)
- <a id="v454--from-v45x"></a><a id="v453--from-v45x"></a><a id="v450--from-v44x"></a><a id="v444--from-v443"></a><a id="v443--from-v442"></a><a id="v442--from-v441"></a><a id="v441--from-v440"></a><a id="v440--from-v437"></a><a id="v436--from-v435"></a><a id="v434--from-v433"></a><a id="v433--from-v432"></a><a id="v432--from-v431"></a><a id="v431--from-v430"></a><a id="v430--from-v42x"></a><a id="v4221--from-v4220"></a><a id="v4220--from-v4219"></a><a id="v4219--from-v4218"></a><a id="v4218--from-v4217"></a><a id="v4217--from-v4216"></a><a id="v4216--from-v4215"></a><a id="v4215--from-v4214"></a><a id="v4214--from-v4213"></a><a id="v4213--from-v4212"></a><a id="v4212--from-v4211"></a><a id="v4211--from-v4210"></a><a id="config-entries-on-schema-versions-4-to-10-could-not-be-migrated"></a><a id="fifteen-entities-report-unknown-rather-than-unavailable"></a><a id="room-history-counts-a-room-the-robot-cleaned-in-even-if-it-did-not-finish"></a><a id="live-state-goes-unavailable-when-the-robot-cannot-be-reached"></a><a id="side-brush-and-clean-base-bag-reset-buttons-on-local-robots"></a><a id="under-the-hood"></a><a id="v4210--from-v429"></a><a id="v429--from-v428"></a><a id="v428--from-v427"></a><a id="v427--from-v426"></a><a id="v426--from-v425"></a><a id="v425--from-v424"></a><a id="v424--from-v423"></a><a id="v423--from-v422"></a><a id="v422--from-v421"></a><a id="v421--from-v420"></a><a id="v420--from-any-41x"></a><a id="v420b7--from-v420b6"></a><a id="v420b6--from-v420b5"></a><a id="v420b5--from-v420b4"></a><a id="v420b4--from-v420b3"></a><a id="v420b3--from-v420b2"></a><a id="v420b2--from-v420b1"></a><a id="v420b1--from-v412"></a><a id="v414--from-v41x"></a><a id="v410--from-v40x"></a><a id="v400-alpha--from-any-v3x"></a><a id="upgrading-to-v340"></a><a id="upgrading-to-v330"></a><a id="upgrading-to-v300"></a><a id="upgrading-to-v310"></a><a id="upgrading-to-v320"></a><a id="upgrading-to-v321"></a>[4.5.x and older](https://github.com/johnnyh1975/ha_roomba_plus/blob/v4.9.2/docs/UPGRADING.md#older-versions), as the documentation of 4.9.2 had them. Read the line of your version there, then 4.6.x and everything above.

---

[Documentation home](README.md) · [Troubleshooting](TROUBLESHOOTING.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
