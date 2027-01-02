[Roomba+](../../README.md) › [Documentation](../README.md) › Schedules, presence and demand cleaning

# Schedules, presence and demand cleaning

The robot's schedule as a calendar, schedules that wait until everyone is out, cleaning when the floor is dirtier than usual, and rooms that are due. Holding a single start back while a door is open: [Start only when the house is ready](start-conditions.md).

## The schedule as a calendar

**Applies to:** all robots · on by default (Configure → Behavior → *Show cleaning schedules as a calendar*)

![The robot's cleaning schedule in Home Assistant's calendar, as recurring cleaning events on three weekdays](../images/schedule-calendar.png)

`calendar.{name}_schedule` (`calendar.{name}_prime_schedule` on a Prime robot set up before 4.8) shows the robot's cleaning schedule as recurring Home Assistant calendar events. An empty calendar means no schedule is set. Each event lasts a fixed 60 minutes: iRobot's schedule carries a start time only, never a duration.

**You can write to it on every generation**: create, move or delete a cleaning in the calendar and it reaches the robot. A write replaces the robot's whole list, so entries Roomba+ does not understand are carried through untouched, and a 21st entry raises an error rather than losing one.

- **Without a repeat rule it cleans once**, on any date. What the robot cannot keep, Home Assistant starts: every single cleaning on a 900-series or older, which knows one time for each weekday, and on an i-, s- or j-series one more than six days ahead. Home Assistant has to be running at that time; up to 15 minutes late it still starts. It is left out while the schedule is on hold or the robot is cleaning already.
- **Rooms and zones:** name them in the title, the description or the location, such as "Cleaning: Kitchen". Another title, such as "Morning", cleans the whole home in a new event and leaves the rooms of an existing one alone. The bare title "Cleaning" is the whole home in both. Robots without a Smart Map, such as the 900-series, clean the whole home only.
- **How it repeats:** every week, and on Prime also every two weeks or monthly. Anything else is refused.
- **Two cleanings on a day** have to be three hours apart on an i-, s- or j-series. A 900-series or older has one a day, so an event on a day that is taken is refused.

**What an event stands for.** On a Classic robot it is one day of a stored cleaning: moving it leaves the other days alone. On Prime it is the whole schedule: a new time counts for all its days, and the title becomes its name.

## Changing schedules from a script or a dashboard

**Applies to:** all robots

**Three actions** change the schedule, on every generation, whether or not the calendar is shown:

| Action | What it does |
|---|---|
| `roomba_plus.create_schedule` | adds a schedule: days, time, how often, and the rooms with their settings |
| `roomba_plus.update_schedule` | changes one; only the fields you fill in change |
| `roomba_plus.delete_schedule` | removes one |

On Prime, each schedule has a switch to turn it on and off, and it is the target of an update or delete; by `schedule_id` the actions reach the schedules the REST list shows, never quiet hours. On Classic, the robot is the target, with the schedule's `schedule_id` as `GET /api/roomba_plus/{entry_id}/schedules` lists it ([REST API](../API.md)): on a 900-series or older the weekday, such as `mon`; on an i-, s- or j-series the entry's days, such as `mon-wed-fri`. The robot works on Prime too.

**The actions are the same for every robot.** What a robot cannot store is refused with a message rather than stored differently:

| | 900-series and older | i-, s-, j-series | Prime |
|---|---|---|---|
| rooms and zones, with their passes | no | yes | yes |
| how often | weekly; once [in the calendar](#the-schedule-as-a-calendar) | weekly, once | weekly, once, every two weeks, monthly |
| several cleanings a day | no | three hours apart | yes |
| off, but kept | no | yes | yes |
| gentle mode of a room | no | yes | no |
| pad wetness | no | robots that mop | robots that mop |
| a name | no | no | yes |

On a 900-series or older each day is a schedule of its own, so a call with three days makes three.

**A day that another schedule already cleans on:** `replace_day: true` takes the day out of the other schedule. `allow_same_day: true` adds a second cleaning beside it. With neither, a Classic robot refuses the day, and a Prime robot cleans twice. Two cleanings that are too close are refused, also when only the time of a day they already share changes. Changes on one robot go one at a time, the calendar's included.

### Rooms in a schedule

**Applies to:** i-, s- and j-series with a Smart Map · Prime. A robot without a Smart Map, such as the 900-series, knows neither rooms nor zones and cleans the whole home.

Name the rooms, and they are cleaned in the order given. Settings for single rooms go in `room_passes`, each `{name, two_pass, gentle}`: a room's own passes (`two_pass: false` is one pass, also on a robot set to automatic passes) and, on a Classic robot, gentle mode ("Careful Drive" in the iRobot app).

```yaml
action: roomba_plus.create_schedule
target:
  entity_id: vacuum.roomba
data:
  days: [mon, thu]
  time: "09:00:00"
  rooms: [Kitchen, Hallway]
  room_passes:
    - name: Kitchen
      two_pass: true
```

`room_passes` and `pad_wetness` need `rooms` in the same call. On a Classic robot, Roomba+ needs the room names from your iRobot account or under Configure.

**Naming a room.** By name, or by id as the REST list shows it (`map/12`, `map/zid_3`). The ids are also on the *Select room or zone* as `segment_id`. A name is looked up on the schedule's own map first. It means a room, or a zone where no room has that name. The rooms of one schedule are on one map.

**Changing the rooms.** A room that stays keeps its settings, unless the call names new ones. An added room is cleaned like the schedule's first room, and a zone like its first zone. In a new schedule a room is cleaned as in your other schedules that have it.

**The whole home.** `rooms: []` turns a schedule with rooms into one for the whole home, and a new schedule without `rooms` is one. On Prime this needs one schedule for the whole home that was made in the iRobot app, because the app's form for it is not known otherwise. Without one the action says so.

### Several robots in one household

**Applies to:** Prime

The REST list marks each schedule's robot.

- **A schedule that names a robot belongs to that robot.** Its switch, its calendar events and its part in *Next clean* are there, if the robot is set up in Roomba+. Another robot does not show it and cannot change or delete it, in the calendar either.
- **A schedule that names no robot is the household's** and stays on every robot.
- **Until a schedule names this robot**, or once its last one is deleted, every schedule shows on it. Only those that name this robot or none can be changed here.

### What the actions return, and what an update leaves alone

**Applies to:** all robots

**The answer is what the robot stored.** Called with a response variable, `create_schedule` and `update_schedule` return the schedule as the robot reports it back, in the shape of the REST list, with `confirmed: true`, and in `ids` every schedule the write left on those days (on Prime the one schedule). A Classic robot has 10 seconds to report it; if it has not, or the read on Prime failed, the answer is the schedule as sent, with `confirmed: false`. On Prime a create also answers the container's `household_schedule_id`. The switch of a new Prime schedule appears a moment later, so `switch` is `null` in that answer. `delete_schedule` returns `{"deleted": "<id>"}`.

**An update changes only what you name**: Roomba+ reads the schedule first, because neither the robot nor the cloud has a partial update and a plain write would drop the days you did not mention. Editing in the calendar dialog takes the same path; Home Assistant sends only the fields you touched, so the frequency and the days are kept.

## Presence-aware scheduling

**Applies to:** Smart Map robots and Braava (the robot's schedule hold) · Prime · off by default

Keep the robot's schedule on hold while someone is home, and release it when everyone has left.

Configure → **Presence-aware scheduling**

| Option | What it does | Default |
|---|---|---|
| Enable | Turns it on | off |
| Tracked persons | One or more `person.*` entities | — |
| Mode | *Unfreeze when all away*, or *Fire event (manual control)* | Unfreeze when all away |
| Delay after leaving | Minutes to wait before releasing the hold (0–60) | 5 min |

Roomba+ only puts back a hold it set itself; a hold you set with the *Schedule hold* switch is left alone, also while everyone is away. It acts once per absence; the next one begins when someone has been home. While the schedule is on hold, by either, `sensor.{name}_next_clean` is unknown, since the robot will not run it, and its attribute `held` is `true`.

Two events are there for your own automations, on Classic and Prime alike:

| Event | When it fires |
|---|---|
| `roomba_plus_all_away` | Everyone has left and the delay is over; only with *Fire event (manual control)* |
| `roomba_plus_person_detected_during_clean` | Everyone was away, the first person comes home, and the robot is cleaning. In both modes, whether a schedule, an automation or you started it. Not when somebody was home all along |

[An automation that pauses the robot then](../AUTOMATIONS.md#pause-when-someone-comes-home-mid-clean).

**On Prime** the robot has no schedule hold, so Roomba+ switches the robot's schedules off instead, and the iRobot app shows them off:

- When someone comes home after everyone was away, the schedules go off. When everyone has left again, Roomba+ switches back on only the ones it switched off itself, also across a restart of Home Assistant. One you turned off stays off.
- Quiet hours are left alone, and so are the schedules of another robot in the household once its schedules carry their robot.
- Switching the feature off, removing every tracked person or choosing *Fire event* during a pause switches the schedules back on at the next start. Removing the integration does not, so switch the feature off first.

**Presence analytics** come with it:

| Sensor | Notes |
|---|---|
| Clean opportunities (7 days) | Away windows long enough for a full clean |
| Clean utilisation (7 days) | Share of those windows that ended in a clean |
| Next likely clean window | The hour most cleans of the last 14 days began in |
| Optimal clean window | The best hour today; `window_is_today` says whether it is today or tomorrow |

## Demand cleaning

**Applies to:** Smart Map robots with the iRobot account · Prime · off by default

Start an extra clean when the floor is clearly dirtier than usual.

Configure → **Demand cleaning**

| Option | Default | What it does |
|---|---|---|
| Enable demand cleaning | off | Turns it on |
| Trigger multiplier | 1.5 | Classic: start when the mission's dirt is above the robot's usual level times this |

**Classic.** After each mission the dirt the robot reported is compared with its usual level for that weekday (or the 30-day median). A clean starts only when every gate is open: the robot is idle, no blocking sensor is on, everyone tracked is away (if presence mode says so), and the last demand clean is at least 6 hours ago. `binary_sensor.{name}_demand_clean_blocked` is on while a gate is closed, and `blocking_reason` names it.

**Prime.** The robot rates each room itself and sends its own threshold with the scores, so the step has the switch alone. After each finished mission that Home Assistant saw run, Roomba+ asks the robot and starts the dirtiest room past the threshold: one room, with the same gates and the same 6-hour gap, only with the robot on its dock, on the floor it is on. The gates are checked again right before the command. The mission sensor's `unfinished_rooms` attribute fills whenever the scores are read. There is no `demand_clean_blocked` sensor on Prime yet.

`roomba_plus.auto_clean_dirty_rooms` cleans the dirty rooms on demand: on Classic the rooms dirtier than your household's average, on Prime the rooms the robot rates dirty. Switching demand cleaning or presence scheduling on or off reloads the robot, so it takes effect at once.

## Rooms that are due

**Applies to:** Smart Map robots with the iRobot account · Prime

- **`sensor.{name}_rooms_overdue`** lists the rooms due for a clean. Each room's rhythm is learned from its own history. On a Smart Map robot, Configure → *Cleaning frequency per room* sets a fixed one (daily, every 2 days, 3× a week, weekly). The attributes carry a suggested interval per room and `daily_suggested`, the rooms that get dirty fast.
- **`roomba_plus.clean_overdue_rooms`** cleans everything that is due, worst first, in a route planned from the dock. It does nothing when nothing is due, so it is safe to call daily from an automation.
- **Cleaning cadence health**: a room that has gone clearly longer than its own usual rhythm without a clean gets a repair issue. The same is in the [REST API](../API.md) as `format=zone_coverage_health`.
- **Dirt and other sensors** (optional): pick sensors such as humidity or pollen under Configure → Behavior → *Correlate dirt with sensors*. After 30 missions Roomba+ reports whether the robot collects more dirt when they are high. Calculated locally.

---

[Documentation home](../README.md) · [Troubleshooting](../TROUBLESHOOTING.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
