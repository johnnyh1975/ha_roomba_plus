[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Schedules

# Schedules

What a robot can store, whose a schedule is, and how the calendar, the switches, the actions and presence write it without undoing each other.

**Applies to:** all robots, unless a rule says otherwise. What the user does with it is in
[Schedules, presence and demand cleaning](../guides/schedules.md).

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| know what a robot can store | [Three formats](#three-formats) |
| write a schedule | [Writing](#writing) |
| know which robot a schedule belongs to | [Whose a schedule is](#whose-a-schedule-is) |
| change the calendar | [The calendar](#the-calendar) |
| know what presence switches off and on | [Presence](#presence) |

## Before you change something

| To change … | Function | Tests |
|---|---|---|
| the list a dashboard reads | `schedules_payload` in [`schedules.py`](../../custom_components/roomba_plus/schedules.py) | `TestThePayload` in [`test_schedules.py`](../../tests/test_schedules.py) |
| what a Classic robot is sent | `async_edit` in [`classic_schedule_actions.py`](../../custom_components/roomba_plus/classic_schedule_actions.py); the message itself is made by [roombapy-prime](https://github.com/johnnyh1975/roombapy-prime/blob/main/docs/protocol/settings.md#several-schedules-of-a-classic-robot-at-once) | `TestOneWriteAtATime`, `TestTheAnswerIsWhatTheRobotStored` in [`test_classic_schedule_actions.py`](../../tests/test_classic_schedule_actions.py) |
| the actions on Classic | `async_create`, `async_update` in [`classic_schedule_actions.py`](../../custom_components/roomba_plus/classic_schedule_actions.py) | `TestCreate`, `TestUpdate`, `TestRoomSchedules` in [`test_classic_schedule_actions.py`](../../tests/test_classic_schedule_actions.py) |
| the actions on Prime | `_reshaped_options`, `_resolve_rooms` in [`prime_schedule_services.py`](../../custom_components/roomba_plus/prime_schedule_services.py) | `TestReshapedOptions`, `TestResolveRooms` in [`test_prime_schedule_services.py`](../../tests/test_prime_schedule_services.py) |
| the switches | `build_prime_schedule_switches`, `_schedule_label` in [`prime_schedule_switch.py`](../../custom_components/roomba_plus/prime_schedule_switch.py) | `TestTogglingASchedule`, `TestSwitchLabelsTellSchedulesApart` in [`test_prime_schedule_switch.py`](../../tests/test_prime_schedule_switch.py) |
| when a cleaning is shown | `parse_schedule_occurrences`, `parse_prime_schedule_occurrences` in [`schedule_parser.py`](../../custom_components/roomba_plus/schedule_parser.py) | [`test_schedule_parser.py`](../../tests/test_schedule_parser.py) |
| what an edit in the calendar does | `async_update_event` in [`calendar.py`](../../custom_components/roomba_plus/calendar.py), `_days_for_update` | `TestCalendarEventsCanBeEdited`, `TestBydayIsReadOnAnEdit` in [`test_calendar.py`](../../tests/test_calendar.py); Classic: [`test_classic_calendar_events.py`](../../tests/test_classic_calendar_events.py) |
| presence | `_set_schedules_paused` in [`presence_manager.py`](../../custom_components/roomba_plus/presence_manager.py) | `TestPrimePausesSchedulesInsteadOfHolding`, `TestRobotUnreachable` in [`test_presence_manager.py`](../../tests/test_presence_manager.py) |

## Three formats

| | `classic_legacy` | `classic_rooms` | `prime` |
|---|---|---|---|
| robots | 900 series and older | i, s and j series | Prime |
| stored | on the robot, `cleanSchedule` | on the robot, `cleanSchedule2` | in iRobot's cloud, for the household |
| shape | one time for each weekday | a list of entries: days, time, weekly or once, on or off, command | schedules in containers |
| the id Roomba+ gives | the day, `mon` | the days, `mon-wed-fri` | the cloud's own |
| cleanings a day | one | several, three hours apart | several |
| rooms | no | yes | yes |
| off, but kept | no | yes | yes |
| name, frequency, pad wetness | no | no | yes |

All count the days from Sunday, which is 0. Python counts from Monday.

A Classic id changes when the days change. So the actions answer with the ids their write left behind, and two entries with the same
days are told apart by `~2`.

### The robot picks the format

A robot gets its schedule back under the key it reported. Under the other key it would hold two schedules that compete. The two differ
in type: `cleanSchedule` is an object, `cleanSchedule2` a list. A robot refuses the wrong type.

**Tried before:** everything not an object was read as empty. Every i, s and j robot could not be written to, without an error.

**Code:** `schedule_key` in [`schedule_parser.py`](../../custom_components/roomba_plus/schedule_parser.py), `schedule_format` in [`schedules.py`](../../custom_components/roomba_plus/schedules.py).

### What a robot cannot store is refused

A schedule stored a little differently sends the robot out at a time or into a room nobody chose. So what the format lacks is refused,
with a message of its own. The same goes for recurrences: "every third Tuesday" is not made weekly.

`LIMITS` tells a dashboard beforehand what the robot can store.

**Code:** `_check_robot_and_frequency` in [`calendar.py`](../../custom_components/roomba_plus/calendar.py), `_refuse_what_it_cannot_hold` in [`classic_schedule_actions.py`](../../custom_components/roomba_plus/classic_schedule_actions.py), `_frequency_from_rrule` in [`calendar.py`](../../custom_components/roomba_plus/calendar.py).

### What `cleanSchedule2` demands

**Applies to:** i, s and j series.

| Field | Rule in the firmware |
|---|---|
| `type` | 0 or 1, see [below](#type-says-weekly-or-once). Another value is refused |
| `enabled` | required |
| `cmd` or `cmdStr` | one of them is required; lewis firmware refuses `cmdStr`. Roomba+ writes `{"command": "start"}` when no room is named |
| `start` | `day` is a list and not empty, `hour` 0 to 23, `min` 0 to 59 |
| the list | 21 entries at most |

An entry that breaks a rule is dropped with a line in the robot's own log. Nothing comes back over the connection.

Some robots store the command as `cmdStr`: the same JSON as text, with `'` for `"`. `schedule2_command` reads both forms, and
everybody has to ask it.

**Seen on:** the error texts in the firmware (lewis, ruby); `cmdStr` on an S9+ (#296).

**Code:** `SCHEDULE2_MAX_ENTRIES` in [`classic_schedule_actions.py`](../../custom_components/roomba_plus/classic_schedule_actions.py), `schedule2_command` in [`schedule_parser.py`](../../custom_components/roomba_plus/schedule_parser.py).

### `type` says weekly or once

**Applies to:** i, s and j series.

0 is weekly, 1 is once. Any other value, and none, is read as weekly.

A one-time entry has a weekday and no date. So its cleaning is the first that fits from now on, and the calendar shows it once, without a
rule. For an hour after its start it stays where it is, as [the event may still run](#an-event-ends-when-the-robot-does).

Roomba+ makes weekly entries only. A one-time entry made elsewhere stays one when its days, time or rooms change, and becomes weekly when the
change asks for it: `frequency: weekly`, or a rule in the calendar. An edit in the calendar takes the weekday of the new date, not the
date: a cleaning moved by more than a week runs in the week ahead.

**Not confirmed:** nobody has recorded an entry with `type` 1, nor whether the robot deletes one after it ran or switches it off. An entry
that stays on would show again a week later.

**Seen on:** `type` 0 beside `cmdStr` on a j7 (sapphire 24.29.3), a j9 (ruby 24.29.1) and a Braava m6 (sanmarino 22.29.6). So it does not name the
form of the command.

**Tried before:** reading `type` as the form of the command. A one-time cleaning showed in every week.

**Code:** `is_one_time`, `one_time_start` in [`schedule_parser.py`](../../custom_components/roomba_plus/schedule_parser.py), `async_update` in [`classic_schedule_actions.py`](../../custom_components/roomba_plus/classic_schedule_actions.py).

## Writing

### A write replaces everything

Neither a robot nor the cloud changes a part. A Classic write replaces the whole schedule, a Prime write the whole container. What is
left out is deleted. So every write reads, changes one thing and sends all of it. Four things follow:

1. **Under a lock, from reading to writing.** Otherwise two writers read the same state, and the second undoes the first.
   Turning off a group of switches is enough. The Classic lock belongs to the robot, and roombapy-prime holds it. The Prime lock belongs to
   the household, because two robots of it write the same containers, each perhaps with a login of its own.
2. **Never from a failed read.** On Prime, the library reads, changes and writes in one call, and its error reaches the user.
   `async_read_schedule_containers`, for showing, returns None when it failed and an empty list when there is nothing.
3. **What Roomba+ does not understand is passed on unchanged.** An entry without days stays where it is.
4. **An entry for several days loses only the day in question.**

A Prime schedule is therefore changed only with `edit_schedule` and `remove_schedule` of `PrimeRest`. They take its ids and
give the change the schedule as the cloud has it at that moment. `schedule_to_change` makes the one from the ids.

A Classic schedule is changed only with `async_edit`. It hands a function all schedules of the robot, in its order, and sends what the
function returns. Rules are checked in that function, because only there the schedules are the ones that the write replaces. What needs
time, such as looking up rooms, comes before. Both formats take the same way: on `cleanSchedule` each day is a schedule of its own.

The days of a `Schedule` of roombapy-prime count from Monday, which is 0. Everywhere else here they count from Sunday.

**Seen on:** two switches turned off at once, of which one came back on.

**Code:** `async_edit`, `without_days` in [`classic_schedule_actions.py`](../../custom_components/roomba_plus/classic_schedule_actions.py), `_household_lock`, `edit_schedule`, `remove_schedule` in [`prime_rest.py`](../../custom_components/roomba_plus/prime_rest.py), `schedule_to_change` in [`prime_schedule_switch.py`](../../custom_components/roomba_plus/prime_schedule_switch.py).

### The answer is what the robot stored

A Classic robot has ten seconds to report the schedule, a Prime one is read again. That is the answer, also when a time or the
order differs. If nothing comes, the answer is what was sent, with `confirmed: false`. The fresh state goes to the coordinator, so that
switches, calendar and "Next clean" show it at once and not up to 15 minutes later.

**Code:** `async_edit`, `_answer` in [`classic_schedule_actions.py`](../../custom_components/roomba_plus/classic_schedule_actions.py), `_read_back` in [`prime_schedule_services.py`](../../custom_components/roomba_plus/prime_schedule_services.py).

### No day is taken silently

**Applies to:** Classic.

A day another schedule holds is refused. `replace_day` takes it out of the other one, `allow_same_day` puts a second cleaning
beside it, three hours apart at least, as the app and the firmware have it. If both are given, `replace_day` wins.

Only what the call brings together is checked: all shared days when the time changes, else the days gained. Two cleanings the app
put close together can still be switched off.

The calendar has no place to ask. There, a second cleaning is put beside the first, if they are three hours apart. A robot with one
cleaning a day refuses it.

### An event is one day of one entry

**Applies to:** the calendar on Classic.

An entry for three weekdays shows as three events. `event_uid` names an event by its day, time and rooms, not by its place in the
list, which may change in between. An edit takes that day out of the entry and writes a copy of it with the new day and time, so
that rooms and settings stay, and other entries of the day too.

**Code:** `async_move`, `async_remove` in [`classic_calendar_events.py`](../../custom_components/roomba_plus/classic_calendar_events.py).

**Code:** `refuse_too_close`, `async_update` in [`classic_schedule_actions.py`](../../custom_components/roomba_plus/classic_schedule_actions.py).

### A new Prime schedule starts from an existing one

The cloud answers a schedule built from nothing with an error. So a new one takes the options of an existing schedule and changes them. The
first that fits is used, the robot's own before the household's. Never one of another robot, whose id would be copied, and never quiet hours, whose
end would be copied. A household without a schedule has to make its first in the app.

`schedule_id`, `created_time` and `is_smart_clean_fav` are given by the cloud and left out, not sent as null.

`add_schedule()` of roombapy-prime is not used for this: it makes weekly schedules only, and has no place for a command taken from
another schedule.

**Seen on:** Prime account of a tester: three rounds of create, change and delete.

**Code:** `schedule_templates` in [`schedules.py`](../../custom_components/roomba_plus/schedules.py), `_async_create_from_template` in [`prime_schedule_services.py`](../../custom_components/roomba_plus/prime_schedule_services.py).

### An update keeps what nobody named

This is about rooms above all. A room that stays keeps its settings as a whole, also those Roomba+ does not know. On Classic, what the call
says about passes and gentle mode is laid over them. Rooms are compared by type and number on the same map, since
[zone 3 is not room 3](room-commands.md).

| `rooms` in the call | Classic | Prime |
|---|---|---|
| left out | the rooms stay | the rooms stay |
| `[]` | becomes a whole-home clean | refused if it has rooms: an empty list was never tried against the cloud |
| rooms, in a whole-home schedule | becomes one for these rooms | refused: its command has no place for them |
| rooms of two maps | refused | refused |

On Prime a new room takes the settings of the schedule's first room, and a zone those of its first zone. A kitchen added to a
mopping schedule is mopped.

**Code:** `Rooms` in [`classic_schedule_actions.py`](../../custom_components/roomba_plus/classic_schedule_actions.py), `_resolve_rooms`, `_check_room_commands` in [`prime_schedule_services.py`](../../custom_components/roomba_plus/prime_schedule_services.py).

### What a room in a schedule can be called

**Applies to:** Prime.

In this order:

1. a name on the schedule's own map, a room before a zone
2. a name on another map: refused as a room of another map, not taken as the number here
3. an id as the list gives it: `map/12`, `map/zid_3`, `zid_3`
4. a bare number: the type it has in this schedule, else in the household's others, else a room. For a new schedule, the type in the
   one it starts from does not count

**Tried before:** every bare number as a room. The calendar passes zones as numbers, and moving a zone's schedule made it one for the room
of that number.

**Code:** `_resolve_rooms` in [`prime_schedule_services.py`](../../custom_components/roomba_plus/prime_schedule_services.py).

## Whose a schedule is

**Applies to:** Prime.

A Prime robot gets the schedules of its household, with those of the other robots. Each may name its robot in `asset_id`. Whether that is always
the id Roomba+ knows is not confirmed for every household. So there are two questions:

| Question | Function | Used by |
|---|---|---|
| may it be another robot's? | `schedule_owner` | presence, templates for new schedules |
| is it, provably? | `of_another_robot` | switches, calendar, "Next clean", the list, the refusal of the actions |

The second is answered yes only when some schedule names this robot, because then the ids are comparable. To hide a robot's own
schedules would be worse than to show another's. As all that show a schedule ask the same question as the actions, a schedule that is shown can
be changed.

Deleted schedules do not count, quiet hours do.

**Code:** [`schedule_ownership.py`](../../custom_components/roomba_plus/schedule_ownership.py).

### Quiet hours arrive among the schedules

Quiet hours have an `end`, a cleaning has none. That is the only mark. They get no switch, no event and are no template: a switch would write
the household's quiet hours from what Roomba+ had read. For the same reason a schedule whose `enabled` was not sent is left out. Not sent is
not off.

Quiet hours are only shown. The library could write them, but a Prime robot was seen cleaning within its own.

**Seen on:** two switches with times the app showed nowhere. They were quiet hours set in the old app.

**Code:** `build_prime_schedule_switches`, `quiet_hours_windows` in [`prime_schedule_switch.py`](../../custom_components/roomba_plus/prime_schedule_switch.py), `is_listed` in [`schedules.py`](../../custom_components/roomba_plus/schedules.py).

## The switches

**Applies to:** Prime.

### One switch for each schedule

A single switch for all could not say what it means when some are on, nor which to turn on again. The id comes from the schedule, not
from its place in the list, which moves when one is deleted.

A failed read keeps the last state. A schedule that is gone makes its switch unavailable, not off: an automation may have it as a condition.

**Code:** `PrimeScheduleSwitch` in [`prime_schedule_switch.py`](../../custom_components/roomba_plus/prime_schedule_switch.py).

### The label is made of rooms, days and time

The app names every schedule "Regular Schedule" and shows the name nowhere. So a label is built: two rooms, "+3" for the rest, the days, the
time. The days are needed: a tester had two schedules for the same rooms at the same time.

It follows a change in the app. Home Assistant remembers a name, so that memory is cleared. The entity id comes
from the schedule's id and never changes.

**Code:** `_schedule_label`, `_schedule_days`, `_refresh_label` in [`prime_schedule_switch.py`](../../custom_components/roomba_plus/prime_schedule_switch.py).

## The calendar

### An event is made from the schedule every time

Nothing the user types in an event is kept. The text is searched for rooms and a mode, those go into the schedule, and the event is written anew from
it. So a misreading is visible where it was typed, and an event that is only moved keeps its rooms, because its text gives the same
rooms again.

| Read from the text | How |
|---|---|
| rooms and zones | title, description and location, against the names of all maps. No match in a text is refused: the new schedule would get the rooms of the one it starts from |
| mode | a list of words in eight languages. "then" between two verbs means one after the other. No word leaves the mode as it is |
| pad wetness | not read: a number in a sentence is a guess |

The end time is ignored, as a schedule has none.

**Seen on:** #71: every event a user made became "Cleaning: Kitchen".

**Code:** `async_create_event` in [`calendar.py`](../../custom_components/roomba_plus/calendar.py), `match_mode` in [`calendar_modes.py`](../../custom_components/roomba_plus/calendar_modes.py).

### An event needs an id and a rule

Without a `uid`, Home Assistant cannot call edit or delete. Without an `rrule` its dialog offers no weekday. On Prime the id is the schedule's, on
Classic the weekday.

**Tried before:** neither. Both handlers were there, and nobody could reach them.

**Code:** `_to_calendar_event`, `_weekly_rrule` in [`calendar.py`](../../custom_components/roomba_plus/calendar.py).

### An edit is about the whole schedule

Home Assistant hands over one occurrence and leaves out what was not touched. A robot knows no single occurrence. So on Prime:

| The edit | The days |
|---|---|
| names days in its rule | these |
| names none, the schedule has one day | the day the event was moved to |
| names none, the schedule has several | they stay |

Without a rule the frequency stays too. For a new event, no rule means once.

**Seen on:** a schedule for three days, moved by an hour, which became one for a single day.

**Code:** `_days_for_update` in [`prime_schedule_services.py`](../../custom_components/roomba_plus/prime_schedule_services.py), `async_update_event` in [`calendar.py`](../../custom_components/roomba_plus/calendar.py).

### A single cleaning moves with its date

**Applies to:** Prime.

A single cleaning runs on the first of its days from `options.after` on. So an event moved to another day takes that date along, unless the
day is within a week of the stored date: then the date leads there already and stays. A time stored in it is set to midnight, or it could
lie after the start. A single cleaning made from another one gets its own date the same way.

Without a date in the schedule none is added. The event has no rule, so that an edit does not make it weekly.

**Not confirmed:** nobody has moved a single cleaning on a real account. That the cloud counts from the date as Roomba+ does is an assumption.

**Tried before:** keeping the date. A cleaning moved by two weeks came back to its old day, one moved a day ahead came a week late.

**Code:** `_on_date` in [`prime_schedule_services.py`](../../custom_components/roomba_plus/prime_schedule_services.py).

### An event ends when the robot does

A schedule has a start and no length. An event lasts an hour. For a Prime schedule with rooms, it is the sum of iRobot's
estimates for them in the mode it uses. If one is missing the hour stays, since too short is worse than too long.

A Prime robot that is seen to have finished ends the running event. It must be in a resting phase and its cycle must be `none`: it also docks during a
mission, to wash the pad or to charge.

The calendar is on while an event runs. So it looks back by an hour, or the cleaning that has started would be missing.

**Seen on:** `phase=padWash cycle=clean` within a mission, `phase=charge cycle=none` after it.

**Code:** `_estimated_end`, `_robot_has_stopped` in [`calendar.py`](../../custom_components/roomba_plus/calendar.py), `DEFAULT_EVENT_DURATION` in [`schedule_parser.py`](../../custom_components/roomba_plus/schedule_parser.py).

### Only weekly and once are shown

**Applies to:** Prime.

Every two weeks and monthly are left out. The cloud does not say in which week the count starts, and the app does not use them. A guess
would show a cleaning on a day without one.

A single cleaning is placed by its date, `options.after`. The cloud deletes it some minutes after it ran. Without a date it is not shown.

**Tried before:** the first fitting weekday of the days on the screen. The cleaning showed again in every later month.

**Seen on:** weekly and once on two Prime accounts. The other two on none.

**Code:** `parse_prime_schedule_occurrences` in [`schedule_parser.py`](../../custom_components/roomba_plus/schedule_parser.py).

### The Prime calendar follows two coordinators

The schedules come from one, the end of a mission from the other. Home Assistant does not poll these entities, so without either
subscription the state stands still. A refresh that fails must not take the entity with it: an empty calendar is better than none.

**Seen on:** a mission from 18:20 to 18:28, for which the calendar was on from 18:28 to 18:43.

**Code:** `PrimeScheduleCalendar` in [`calendar.py`](../../custom_components/roomba_plus/calendar.py).

## Presence

### Only what Roomba+ changed is changed back

A schedule the user has switched off, or a hold they set, is not touched. What Roomba+ paused is written to disk, because a
restart during the pause would leave the schedules off for good. The note is deleted only once the write has gone through. A resume
that has begun is not broken off by somebody coming home; they are paused again after it.

On Prime, each schedule is switched by a write of its own, and noted and shown right after it. So a write that fails leaves the
earlier ones noted. One that somebody switched off between the reading and the write is not noted as paused, and stays off.

**Code:** `_switch_schedule`, `_resume`, `async_load` in [`presence_manager.py`](../../custom_components/roomba_plus/presence_manager.py).

### Classic is held, Prime is switched off

| | Classic | Prime |
|---|---|---|
| what is written | `schedHold` | `enabled` of each schedule |
| in the app | nothing changes | the schedules are off |

A Prime robot takes `schedHold`, reports it back and cleans all the same. On Classic the firmware asks for it right before a scheduled
start. To test it, wait for a due schedule. The app does not show a hold.

**Seen on:** the scheduler in the firmware (lewis, ruby).

**Code:** `_set_schedules_paused`, `_set_sched_hold` in [`presence_manager.py`](../../custom_components/roomba_plus/presence_manager.py).

### An unreachable robot is tried again

Everybody may be away for the day, and no change of presence comes. So a failed write is tried after a minute, five, a quarter of an hour and
then every half hour. A Classic robot is tried as soon as it is back. A new change of presence takes the place of the waiting one.

**Code:** `_robot_unreachable`, `RETRY_DELAYS_S` in [`presence_manager.py`](../../custom_components/roomba_plus/presence_manager.py).

### Two delays, two questions

The delay after leaving asks whether everyone is really gone. The delay before cleaning lets the car leave the drive. Somebody coming home during
either ends both.

**Code:** `_away_delay` in [`presence_manager.py`](../../custom_components/roomba_plus/presence_manager.py).

### Coming home is told, whoever started the cleaning

`roomba_plus_person_detected_during_clean` fires when the first person comes home to an empty house and the robot cleans. Whether Roomba+ then
changes a schedule is a separate question: with *Fire event* it changes none, and there the user's automation needs the event most.

A person whose tracker is lost might be home, so nothing is released. That is no arrival either: the event waits for a person who is home for certain.

**Tried before:** firing it beside the renewed hold. It never came with *Fire event*, on Prime, or for a cleaning in a hold the user had set.

**Code:** `_note_arrival`, `_is_cleaning` in [`presence_manager.py`](../../custom_components/roomba_plus/presence_manager.py).

---

[Development](README.md) · [Room commands](room-commands.md) · [Prime robots](prime-robots.md) · [Documentation home](../README.md)
