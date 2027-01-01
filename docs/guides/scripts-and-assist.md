[Roomba+](../../README.md) › [Documentation](../README.md) › Scripts, Assist and the mission record

# Scripts, Assist and the mission record

Ask Roomba+ about rooms, missions and plans from a script, react to a mission's start, and read the history from outside Home Assistant.

**Assist.** Roomba+ ships no voice sentences of its own: a custom integration has no supported way to. Write a script that uses the actions below, expose it to Assist, and Assist runs it when asked ("how long would the kitchen take?").

## Ask from a script: rooms, missions, plans

*New in 4.6.* **Applies to:** `get_missions` and `get_mission` all robots; `get_rooms` and `plan_clean` Smart Map robots with the account and Prime

Four response actions answer from what Roomba+ already holds; none of them
asks the iRobot cloud, so a call is cheap and works with the account offline.
Call them with `response_variable:` in a script.

- **`get_rooms`**: `read_at`, when the list was last read from the iRobot
  account (Classic; None on Prime), and `rooms`, each with `id`, `name`, `map_id`, `type` (the
  cloud's region type on Classic, None on Prime), `area_id`, `area_name`,
  `estimate_sec` and `estimate_quality`. On a Prime robot with several maps
  the same `id` can be a room of each: `map_id` says which. On Classic the rooms and names are
  the room select's: a name given under Zone management first, then the
  iRobot app's, an unnamed room as "Zone N" (also one whose name in the
  app is its own number, as on the map), hidden rooms left out;
  `clean_room` takes the same names to the same rooms.
- **`get_missions`**: `missions`, newest first, each with when, `result` and
  `type` (as `event.<robot>_mission_result`), `initiator`, `scope`, the rooms
  requested, cleaned, skipped and not reached by name, `area_sqft`,
  `battery_used_pct` and `estimated_duration_min`.
- **`get_mission`**: one mission (`mission_id`, else the latest) with all of
  the above, the battery fields and `room_learning`.
- **`plan_clean`**: the rooms in the order given (`room_name`, a name or a
  list), each with its estimate and quality, `total_sec`, `start`, `end`, and
  with `end_by` whether it `fits`. `total_sec` is the rooms' estimates plus
  the robot's time outside the rooms ([how both are learned](../explanations/estimates.md));
  without rooms, the estimate for the whole home. A recharge on the way is
  not in it. `past_error` (`missions`, `median_error_pct`) says how far
  recent missions' estimates were off, recharges left out. A room without an
  estimate leaves `total_sec` empty rather than a total that silently leaves
  it out. `battery_needed` is the battery `min_battery: auto` would wait for
  (see below), empty where that rule knows nothing or a room name is unknown.

```yaml
- action: roomba_plus.plan_clean
  target:
    entity_id: vacuum.robbie
  data:
    room_name: [Kitchen, Hall]
    end_by: "{{ today_at('17:00') }}"
  response_variable: plan
- if: "{{ plan.fits }}"
  then:
    - action: roomba_plus.clean_room
      target: {entity_id: vacuum.robbie}
      data: {room_name: [Kitchen, Hall]}
```

**Why a room taught nothing** (`room_learning`): each room of the mission
with `seconds`, `accepted` and `reason`: `passage` (reached into, not
cleaned), `not_finished`, `too_short` (under 30 s), `too_long` (over 3 h),
`skipped` (by command), or the mission's own `stuck`, `error`, `cancelled`,
`paused`, which keep every room of it out. The learned figures go through
the same rule, so this is what was learned. `room_learning_source` is
`timeline` (the cloud's room events: Classic with an account, every Prime
mission) or `room_tracking` (Classic without an account, which takes every
room it measures). Missions stored before 4.6 have the timeline form where
their timeline is kept, nothing otherwise.

**Taking a mission out of the learning**: a run that taught a room
nonsense, a closed door for example, can be taken out with
`roomba_plus.exclude_mission_from_learning` and its `mission_id`; the
room's learned time is then what it would be without that run.
`excluded: false` puts it back. The mission stays in the history. The
answer lists each room with `before` and `after` in seconds. Every
mission learned since 4.7.0 can be taken out. For a mission learned
before, Roomba+ works out its runs once from the stored mission; a room
where that does not add up keeps its time and cannot be taken out.

**Estimate quality** (`estimate_quality`): `runs` (measurements in the
room's mean), `spread_sec` (their standard deviation) and `rating`: `high`
from five runs within 15 % of the mean, `medium` from three within 30 %,
`low` otherwise, `none` without a measurement of our own. A figure learned
before 4.6 keeps its mean and count and starts its spread with the next run.

**Battery per mission**: `battery_start_pct`, `battery_end_pct`,
`battery_used_pct`, `battery_used_pct_per_m2` and `battery_recharged`, on
the stored mission and on `sensor.<robot>_last_mission`. The robots report
a percentage, not energy, so the use is the drop in points.

- **With a recharge on the way** (`battery_recharged: true`) the legs are
  added up: from the start to the level it docked at, and from the level
  it went out again at to the end. This works on Classic robots of the i
  and j series and the Braava jet m6, once Roomba+ has measured their
  charging ([why](#the-battery-between-two-reports)). On other robots such
  a mission has no figure.
- **A mission that began before Home Assistant started** has no start level.
- **On Prime** the figures exist for missions Home Assistant saw run; they
  come with the next history sync.

## When a mission starts, and which room it is in

*New in 4.6.* **Applies to:** all robots that clean by room; the start event on all robots

- **`roomba_plus_mission_started`** fires once per mission, mirrored by
  `event.<robot>_mission_started`: `initiator`, `scope` (`rooms`,
  `whole_home`), `rooms`, `areas` (the HA area of each room, or None),
  `mission_number`, `started_at`. Classic reads who and where from the
  mission; Prime from the last command, and only when it is under five
  minutes old: a schedule start issues no command, so an older one would
  describe some other start. What a restart of Home Assistant does to it:
  [below](#when-home-assistant-restarts-during-a-mission).
- **`roomba_plus_room_completed`** fires when a room is done. On Prime
  that is when the robot reports the room as done and has left it: once
  for a room cleaned in two passes, and not for a room that was skipped
  or in which the robot was stopped. On Classic it fires when the robot
  moves on from a room, and the room a mission ends in gets one when the mission
  ends, if the robot cleaned there, the room was not skipped, and the
  robot finished the mission itself: not when it was stopped or sent
  home, ended with an error, or got stuck and gave up. It carries
  `area_id` and `area_name`, None for a room without an area.
- **`sensor.<robot>_current_room`** and **`sensor.<robot>_estimated_end_time`**,
  created with mission progress: the room as a state (attributes
  `current_room_source`, `room_progress_observed`, `next_room`, `area_id`,
  `area_name`, `room_states`) and the expected end, to the minute.
  `room_states` lists each room of the run as `pending`, `operating`,
  `skipped` or `completed`, Matter's words, from the same resolution as the
  room; where the room is an estimate, so are they.
  An automation that follows the robot, such as lights by room, can check
  `current_room_source`: `position` while positions arrive, or on Prime
  once the robot has reported a room,
  `last_position` once they have stopped for a minute and the room no
  longer follows the robot.

The area of a room is the vacuum's segment mapping first and the area name
second, one rule for these events, the sensors and the device tracker.

The events of one mission, in order:

```mermaid
flowchart LR
    A["roomba_plus_<br/>mission_started"] --> B["roomba_plus_<br/>room_completed<br/>(once per room)"]
    B --> C["roomba_plus_<br/>mission_completed"]
    C --- D["roomba_plus_<br/>mission_result"]
    D -- "minutes later, Classic<br/>with an account" --> E["roomba_plus_<br/>mission_reported"]
```

Every field of each: [Events](../reference/events.md#event-bus).

### When Home Assistant restarts during a mission

**Applies to:** Classic, unless the row says otherwise

| What happened | What Roomba+ does |
|---|---|
| Home Assistant restarted while the robot cleaned | The mission carries on with its start, battery and recharge so far. No second `mission_started` |
| The mission began while Home Assistant was not running | `mission_started` fires when Home Assistant first sees the robot cleaning. Prime reports only a start it sees |
| Prime: a room was done while Home Assistant was not running | No `room_completed` for it. The room the robot is in gets one as usual |
| It ended while Home Assistant was away for up to ten minutes | It is recorded once Home Assistant has started, with `mission_completed` |
| It ended while Home Assistant was away longer | It is recorded as ended at the last time Home Assistant saved it (every five minutes at most), without an end battery level and without `mission_completed`. With an iRobot account, the cloud's end usually replaces that time |

## When the robot will take the next mission

*New in 4.9.* **Applies to:** Classic

A script that sends one room after another, or hands a room from a
vacuum to a mop, waits for `binary_sensor.<robot>_ready_for_mission`
(*Ready for a new mission*) to turn on, not for the dock:

```mermaid
flowchart LR
    A["Cleans the kitchen"] --> B["On its dock"]
    B --> C["Saves its map<br/>and loads it again<br/>(up to 2 minutes)"]
    C --> D["15 seconds<br/>of quiet"]
    D --> E(["Ready for a new mission:<br/>on"])
    E --> F["Cleans the hallway"]
    B -. "a command sent here<br/>is accepted and dropped" .-> X["Stays on its dock"]
    C -.-> X
```

After each mission a Smart Map robot saves its map and loads it again, up
to two minutes after it docked. A command sent before that is accepted and
dropped, and the robot goes back to charging. The sensor turns on once the
robot is docked with no mission, its map is loaded again (or five minutes
have passed without that showing), and nothing has held it back for 15
seconds. A robot without a Smart Map only needs the 15 seconds.

Its attribute `waiting_for` says what it waits for, and is empty when it is on:

| `waiting_for` | Meaning |
|---|---|
| `mission` | A mission is running |
| `dock` | The robot is not on its dock |
| `map` | The map is not saved and loaded yet |
| `robot` | The robot reports it is not ready for another reason, such as a full bin, an open lid or a low battery; the readiness sensor says which |
| `settle` | The last few seconds |

```yaml
- action: roomba_plus.clean_room
  target: {entity_id: vacuum.downstairs_vac}
  data: {room_name: Kitchen}
- wait_for_trigger:
    - trigger: state
      entity_id: binary_sensor.downstairs_vac_ready_for_mission
      to: "on"
  timeout: "03:00:00"
- action: roomba_plus.clean_room
  target: {entity_id: vacuum.downstairs_mop}
  data: {room_name: Kitchen}
```

The sensor goes off within seconds of the start, when the robot reports
the mission; the trigger above only fires once it comes back on.

## When the cloud has reported a mission

*New in 4.9.* **Applies to:** Classic with an iRobot account

Which rooms a mission cleaned, and how much of each (`last_cleaned_rooms`,
`room_coverage` on the vacuum, the *Last cleaned* sensors per room), come
from iRobot's cloud. It files its report some minutes after the robot
docks, sometimes more than ten. Roomba+ asks about a minute after the
end and, while the report is missing, again at about 2, 4, 8, 15, 30 and 45
minutes. When it is in, `roomba_plus_mission_reported` fires with
`mission_id`, `ended_at`, `rooms`, `room_coverage`, `rooms_source` and
`after_sec` (when Roomba+ asked, counted from the end).

- `rooms` and `room_coverage` are empty for a robot without a Smart Map.
- If the next mission ends first, the earlier one is still reported once
  its report comes, without `rooms` and `room_coverage`: read them from
  the *Last cleaned* sensors.
- A report that arrives only after 45 minutes, through the daily poll or a
  later mission's asks, fires nothing.

A script that judges a room by its coverage waits for this event:

```yaml
- wait_for_trigger:
    - trigger: event
      event_type: roomba_plus_mission_reported
      event_data: {name: Downstairs vac}  # the robot's name in Roomba+
  timeout: "00:50:00"
```

Two more events help a script that sends one room after another:
`roomba_plus_mission_completed` fires once Roomba+ has confirmed the end,
and `roomba_plus_mission_result` fires once per mission with how it
ended. The result sensor does not change when two missions end the same
way, so waiting for it to change can wait in vain.

## Start a room only once the battery covers it

*New in 4.9.* **Applies to:** all robots, on `roomba_plus.clean_room`,
`roomba_plus.clean_zone` and `roomba_plus.smart_start`

A robot started on a room with too little battery goes back to charge in
the middle of it. With `min_battery` the start waits until the battery is
high enough, then goes:

```yaml
- action: roomba_plus.clean_room
  target: {entity_id: vacuum.downstairs_vac}
  data:
    room_name: Kitchen
    min_battery: auto
    max_wait: 180
```

The same in the automation editor, here for the whole home with `smart_start`:

<img src="../images/action-min-battery.png" alt="The Smart start action in the automation editor, with Minimum battery set to auto, a longest wait of 180 minutes and Give up when the wait is over" width="420">

| Field | Values |
|---|---|
| `min_battery` | A percentage, or `auto`: what the rooms used before, with a margin ([how](#what-auto-waits-for)) |
| `max_wait` | How long the start may wait, in minutes (default 120) |
| `after_max_wait` | `start` (start anyway, the default) or `cancel` |

```mermaid
flowchart TD
    A["clean_room, clean_zone or smart_start<br/>with min_battery"] --> B{{"Battery high enough and robot ready?"}}
    B -- yes --> S(["The clean starts"])
    B -- no --> W["The start waits<br/>waiting_start shows it"]
    W -- "battery reached<br/>and robot ready" --> S
    W -- "max_wait is over" --> T{{"after_max_wait"}}
    T -- start --> S
    T -- cancel --> G["Given up:<br/>start_timeout with a reason"]
    W -- "cancel_waiting_start, or<br/>another mission started" --> G
```

- The action itself returns at once. Room and zone names, and the suction
  level, are checked when it is called, not when the start goes.
- For the whole home, use `smart_start` without rooms; it also waits for
  the blocking sensors.
- On a Classic robot on its dock the start also waits for *Ready for a new
  mission* (above). A robot standing in a room starts from there once the
  battery is high enough.
- Each robot has one waiting start; a newer one replaces it.
- A mission running when the start is asked, or starting within 90 seconds
  of it (a `clean_room` sent just before), is waited out. A mission started
  later some other way drops the waiting start.
- A waiting start is not kept across a restart of Home Assistant.

### What `auto` waits for

**Applies to:** all robots

What the rooms used in their last one-room missions, plus 15 % of that,
plus 15 percentage points, rounded up, never below 30 % and never above
95 %. The 15 points are what a robot keeps when it heads home to recharge.

> A room that used 37 % of the battery: 15 + 37 × 1.15 = 57.55, so the
> start waits for 58 %.

- **The room's use** is the median of up to five missions. One that
  recharged on the way counts where its legs could be added up (above).
- **A room never cleaned on its own** uses its time estimate and the
  robot's battery use per minute.
- **The whole home** uses the last whole-home missions of 10 minutes or more.
- **Without any of these** the action is refused and asks for a percentage.
- A room is matched to its missions by its region, so a name given in
  Roomba+ or an alias finds the same missions as the account's name.
- Two passes are not counted on top.

### The battery between two reports

**Applies to:** Classic robots of the i and j series and the Braava jet m6

These robots report their battery only about every 12 minutes, whether it
changed or not. The start, and the battery used by each mission, carry the
last value forward in between:

- **Down** by the robot's use per minute for the time it cleaned or drove.
- **Up** by the rate it charges at, for the time it charged: the median of
  its last five intervals on the dock. Robots charge evenly up to about 90 %
  and slowly above it, so only intervals up to 90 % count, and above 90 %
  the reports decide. Without a measured rate nothing is added, so the start
  never comes earlier than the reports allow.

This begins once a robot has reported on that clock twice, and is kept
across restarts and nights on the dock until the robot reports twice in a
row sooner than ten minutes apart. Robots that report each percentage point
as it changes, and the 600 series, are not carried forward.

The battery sensor keeps the reported value. A script that starts on the
sensor can therefore start a few points too early after a mission, or up to
12 minutes late while the robot charges.

### While a start waits

**Applies to:** all robots

The *Command* event entity reports `start_waiting` when a start begins to
wait, with `needed_battery`, `battery`, `rooms` and `until`, and
`start_timeout` when one is given up, with `reason`:

- `max_wait`: the time ran out with `after_max_wait: cancel`, or while a
  mission was still running;
- `mission_started`: a mission started some other way;
- `start_failed`: the robot did not take the start;
- `cancelled`: `roomba_plus.cancel_waiting_start` dropped it.

The vacuum's `waiting_start` attribute shows it, with `needed_battery`,
`rooms`, `since` and `until`:

| `waiting_for` | Meaning |
|---|---|
| `battery` | The battery is not high enough yet; checked every 30 seconds |
| `ready` | The battery is enough, the robot is not ready yet, such as while it saves and loads its map after a mission; the start goes the moment *Ready for a new mission* turns on |
| `blocking_sensors` | The blocking sensors hold the start back |

Otherwise, and after a restart of Home Assistant, it is empty. A
`smart_start` that waited for the battery and then waits for the
blocking sensors shows empty for a moment in between.

`roomba_plus.cancel_waiting_start` drops the start waiting for the
battery; if none does, the one the blocking sensors hold back. Both at
once take two calls. `vacuum.stop` and `vacuum.return_to_base` leave a
waiting start alone: *Send home after a pause* sends a robot home through
`return_to_base` in the middle of a mission a start may be waiting out.

## When each area was last vacuumed and mopped

*New in 4.6.* **Applies to:** all robots whose rooms are mapped to areas

`sensor.<robot>_area_last_vacuumed_<area id>` and `_area_last_mopped_<area id>`, off by default,
one pair for each HA area the robot's rooms map to. **The value is the
household's**: the newest mission of that kind among all loaded Roomba+
robots, with `robot` and `room` saying which. A kitchen the Roomba vacuums
and the Braava mops has both times on either robot's pair. Vacuum or mop is
the mission's cleaning mode; a vacuum-and-mop mission counts for both, and a
robot that reports no mode is a vacuum, a Braava a mop. An area mapped later
gets its pair at the robot's next mission end.

## Which robots each action works on

**Applies to:** per action, in the table

Every field of every action, and which return data: [Actions](../reference/actions.md). Most act on one robot: target its vacuum entity, or give `entity_id`.

| Action | Robots | What it is for |
|---|---|---|
| `roomba_plus.clean_room` | Smart Map, Prime | Clean rooms by name, in an order, with settings per room ([guide](clean-rooms.md)) |
| `roomba_plus.clean_zone` | Smart Map, Prime | Clean saved zones by name or id |
| `vacuum.clean_area` | Smart Map with the account, Prime; HA 2026.3 | Clean by Home Assistant area ([guide](clean-rooms.md#clean-by-home-assistant-area)) |
| `roomba_plus.smart_start` | all | Start, held back by the blocking sensors ([guide](start-conditions.md)) |
| `roomba_plus.cancel_waiting_start` | all | Drop a start that waits for the battery or the blocking sensors ([above](#start-a-room-only-once-the-battery-covers-it)) |
| `roomba_plus.run_favorite` | with the account | Run a favorite saved in the iRobot app; it carries its own map |
| `roomba_plus.clean_sequence` | all | Start robot B when robot A finishes; if A is at its dock, it waits for A's next clean |
| `roomba_plus.clean_overdue_rooms` | Smart Map with the account, Prime | Clean every room that is due, worst first ([guide](schedules.md#rooms-that-are-due)) |
| `roomba_plus.auto_clean_dirty_rooms` | Smart Map with the account, Prime | Clean the dirty rooms ([guide](schedules.md#demand-cleaning)) |
| `roomba_plus.retry_missed_rooms` | Smart Map with the account, Prime | Clean the rooms the latest mission (or `mission_id`) skipped or did not reach, in its order. "Not reached" is known only where the rooms were seen during the run. `sensor.<robot>_last_mission_summary` lists them beforehand: `rooms_to_retry` is `[]` when no room is missing and `null` when that is not known; `mission_id` is the id this action takes. With several maps, a mission that does not say which map it ran on is refused, unless its rooms are all on only one of them |
| `roomba_plus.advance_room` | Smart Map with the account | Move mission progress on when it sticks on a finished room |
| `roomba_plus.get_rooms` | Smart Map with the account, Prime | Returns the rooms and zones with id, map, area and time estimate |
| `roomba_plus.get_missions`, `get_mission` | all | Return the stored missions, or one in full |
| `roomba_plus.plan_clean` | Smart Map with the account, Prime | Returns what a clean would take, without starting it |
| `roomba_plus.explain_mission` | all | Returns the reason a mission was flagged unusual |
| `roomba_plus.exclude_mission_from_learning` | all | Take one mission's room times out of what the robot learned, or put them back (`excluded: false`) |
| `roomba_plus.maintenance_done`, `maintenance_snooze` | all | Mark a maintenance entry done, or silence it ([guide](maintenance.md)) |
| `roomba_plus.maintenance_forget_learned` | Classic | Forget the intervals learned from your replacements |
| `roomba_plus.reset_filter`, `reset_brush`, `reset_battery`, `reset_pad`, `reset_wheel_cleaning`, `reset_contact_cleaning`, `reset_bin_cleaning` | all | Record a part replaced or a task done now; the same as its button or `maintenance_done` |
| `roomba_plus.reset_robot_profile` | all | Forget what Roomba+ learned about the robot |
| `roomba_plus.create_backup`, `restore_backup` | all | Back up and restore everything Roomba+ stores for a robot ([Moving to Roomba+](../MIGRATING.md#replacing-or-selling-a-robot)) |
| `roomba_plus.debug_capture_start`, `_stop`, `_get` | all | A debug log without `configuration.yaml` or a restart ([Diagnostics](../reference/status-and-controls.md#debug-capture)) |
| `roomba_plus.mission_recording_start`, `_stop`, `_get` | all | A mission recorded for replay as a test ([Diagnostics](../reference/status-and-controls.md#mission-recording)) |
| `roomba_plus.create_schedule`, `update_schedule`, `delete_schedule` | all (Classic: weekly, one cleaning per day) | Write the robot's schedules ([guide](schedules.md)) |
| `roomba_plus.set_quiet_hours` | Prime | Write the household's quiet hours ([guide](start-conditions.md#quiet-hours-do-not-disturb)) |

## Long-term statistics

**Applies to:** all robots

Roomba+ fills up to 365 days of mission history into Home Assistant's long-term statistics at every start. Add a *Statistics graph* card and search for `roomba_plus:`: three series, area cleaned, mission duration and missions completed.

## Reading the history from outside: the REST API

**Applies to:** all robots

```
GET /api/roomba_plus/{entry_id}/mission_history?format=summary|records|hazards|export|zone_coverage_health
POST /api/roomba_plus/{entry_id}/mission_history/import
GET /api/roomba_plus/{entry_id}/digest?date=YYYY-MM-DD
GET /api/roomba_plus/household
GET /api/roomba_plus/{entry_id}/mission/{mission_id}/explain
GET /api/roomba_plus/{entry_id}/mission/{n_mssn}/path
```

`.../mission/{n_mssn}/path` gives a mission's rooms in order with their times ("Kitchen at 09:05, Hallway at 09:23"), room by room rather than a pixel path. Every finished mission's coverage is also served as an image (`…/missions/latest/map.png`) for picture cards and notifications, or as coordinates (`map.json`).

Every parameter, response and a curl example: [REST API](../API.md).

---

[Documentation home](../README.md) · [Troubleshooting](../TROUBLESHOOTING.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
