[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Maintenance

# Maintenance

How Roomba+ knows how long a part lasts, and which part a number of the cloud stands for.

**Applies to:** all robots. Each rule says which.

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| know where an interval comes from | [How long a part lasts](#how-long-a-part-lasts) |
| know what counts before the first change | [Counting starts today](#counting-starts-today) |
| know why a learned interval is odd | [A learned life needs two real changes](#a-learned-life-needs-two-real-changes) |
| know when a cleaning task is due | [Cleaning goes by the calendar](#cleaning-goes-by-the-calendar) |
| know which part an id is | [The cloud's parts have numbers only](#the-clouds-parts-have-numbers-only) |

## Before you change something

| To change … | Function | Tests |
|---|---|---|
| where an interval comes from | `interval_hours` in [`maintenance_store.py`](../../custom_components/roomba_plus/maintenance_store.py) | `TestMaintenanceThresholds`, `TestSeriesProfileIsTheFallback` in [`test_maintenance_store.py`](../../tests/test_maintenance_store.py) |
| what a part starts with | `_phase_data` in [`__init__.py`](../../custom_components/roomba_plus/__init__.py) | `TestPhaseDataSeedsAndWiresManagers`, `TestTheCloudsPartCountersBecomeTheBaseline` in [`test_init.py`](../../tests/test_init.py) |
| which part an id is | `_CLASSIC_PART_SERIES`, `part_role` in [`const.py`](../../custom_components/roomba_plus/const.py) | `TestMaintenanceCloudValues`, `TestPartsTheRobotDoesNotHave` in [`test_maintenance_store.py`](../../tests/test_maintenance_store.py) |
| the cleaning tasks | `CARE_TASKS` in [`const.py`](../../custom_components/roomba_plus/const.py) | `TestCareReminders` in [`test_maintenance_store.py`](../../tests/test_maintenance_store.py) |

## How long a part lasts

**Applies to:** Classic.

The first that is known counts. It is the attribute `interval_source`:

| `interval_source` | From |
|---|---|
| `cloud` | iRobot's own counter for this robot: used and remaining minutes together |
| `learned` | how long the user's last parts lasted |
| `configured` | the hours set in the options |
| `profile` | the robot's series, in `ROBOT_PROFILES` |
| `irobot_budget` | the counters of an i3+, the only robot read in full |

A figure of a series is corrected when a counter of that series was read that is neither used up nor just reset. So far
that was done for the i-series and for the main brushes of the j-series.

iRobot's advice in months is shown beside it and never counted: the counters measure use, months assume it.

**Seen on:** i3+: filter 52.4 h, side brush 156.5 h, main brushes 312.4 h, bag 28.7 h. j9+: main brushes 312.7 h.

**Code:** `interval_hours` in [`maintenance_store.py`](../../custom_components/roomba_plus/maintenance_store.py), `maintenance_profile_hours` in [`const.py`](../../custom_components/roomba_plus/const.py).

## Counting starts today

**Applies to:** Classic.

When Roomba+ first meets a robot that has run for hours, it takes every part as new. Nothing else is known: the last change
may have been yesterday, in iRobot's app. This is done once, and never for a part whose change was recorded.

If the account counts the part, its counter replaces this start with every report, unless a change recorded here is
newer. Neither is entered as a change, because the learned interval is made of changes the user confirmed.

**Tried before:** counting from hour 0. An i3+ with 294 hours was due for everything on the first day, and a 980 showed its side brush
2,102 hours overdue.

**Code:** `_phase_data`, `_phase_cloud` in [`__init__.py`](../../custom_components/roomba_plus/__init__.py), `hydrate_from_cloud_parts` in [`maintenance_store.py`](../../custom_components/roomba_plus/maintenance_store.py).

### A learned life needs two real changes

It is the median of the hours between changes the user recorded. Two kinds of intervals are left out, when they are read, so that
what is stored already is right too:

- one that began at hour 0: the robot's hours were not known then
- one shorter than a quarter of the series' interval: a second press, or a trial. Taught as a life, it makes the next part due after
  hours, and its early change teaches the next

**Seen on:** j9+: 1,556 hours learned for filter, side brush and bag. i7: a filter due after 4 hours.

**Code:** `_learned_hours`, `LEARNED_MIN_SHARE` in [`maintenance_store.py`](../../custom_components/roomba_plus/maintenance_store.py).

### Which report of the cloud counts

The counter is minutes used when it was read, so the hours the robot has run since are added. It gives the start of the part:
the robot's hours less the hours used.

| The report … | |
|---|---|
| has no remaining minutes | is left out. The cloud sends the old part's used minutes for a while after a reset. The part's whole life is kept from the last full report |
| is older than a change recorded here | is left out. Sending the reset to iRobot may have failed |
| has a unit other than minutes | is shown, but not counted with |
| has an id nobody knows | gets its sensor and touches nothing else |

**Seen on:** a new filter with nothing left, minutes after its reset.

**Code:** `hydrate_from_cloud_parts`, `used_hours`, `cloud_full_life_hours` in [`maintenance_store.py`](../../custom_components/roomba_plus/maintenance_store.py).

### 0 hours is not a reading

Until the robot sends its hours, they are unknown, and the last ones seen count. A 600 sends them with the next mission only, not
when Home Assistant connects. A lower number than before is a reading: an update can reset the counter.

**Tried before:** counting with 0. Each part was new after a restart, and a part reset then was as old as the robot afterwards.

**Code:** `hours`, `note_hours` in [`maintenance_store.py`](../../custom_components/roomba_plus/maintenance_store.py).

## Cleaning goes by the calendar

Hair winds around a brush whether the robot ran three hours or ten, and iRobot gives these tasks in days too. With pets
the filter and brushes are due twice as often. For Prime robots iRobot has other intervals for some tasks.

The reminders are off until the user wants them, and then add their entities. The bin has none: iRobot says "after each
use", and a reminder after every mission would be noise.

A task nobody has marked as done counts from the day the reminders were switched on, and so does one last done before that day.
Otherwise all of them would be overdue at once. A new part is also a clean one.

**Code:** `care_due`, `seed_care` in [`maintenance_store.py`](../../custom_components/roomba_plus/maintenance_store.py), `CARE_TASKS`, `CareTask` in [`const.py`](../../custom_components/roomba_plus/const.py).

## One list for every reader

The sensors, the to-do list, the actions, the events and the API all read the same entries. Each has a level:

| | Soon | Due | Overdue |
|---|---|---|---|
| a part to replace | from 80 % of its interval, or as set | at 100 % | seven days after it was first seen due |
| a part to clean | never: with intervals of days it would be noise | on its date | after half an interval more |

An event comes when a level changes, not again after a restart. A change of a part that is also a cleaning is announced once. The
same change read back from the cloud, up to ten minutes apart, is no second one.

A Prime entry of the kind "maintenance" is listed and never due: its counter goes to 0 when the task is done, and whether it ever says that
one is due is not known.

**Code:** `MaintenanceItem`, `MaintenanceTracker`, `replace_level`, `clean_level` in [`maintenance_model.py`](../../custom_components/roomba_plus/maintenance_model.py).

### An error can ask for care

Some errors point to a part, according to iRobot's help page for the code. The task of that part shows the error while it lasts. Without
such a task there is an entry of the kind "check".

- An error that says a part is dirty makes its cleaning due until it is marked as done. A wheel or a contact is often an obstacle or
  the place of the dock, so those go with the error.
- 6 and 25 on Classic are "stuck near a cliff", mostly a real edge: they only show the guide.
- 17, "path blocked", is left out: iRobot names ten things to check, eight of them in the room.
- What is marked as done stays away until the robot reports something else. After half a day without the error it is news again.

A full bin counts only without a Clean Base, which would empty it.

**Seen on:** iRobot's pages for a 980, code by code; its Prime pages for the others.

**Code:** `ERROR_CARE_TASKS_CLASSIC`, `NOT_READY_REASONS`, `apply_error` in [`maintenance_model.py`](../../custom_components/roomba_plus/maintenance_model.py).

## A guide's link is signed

Each task links to a page with its guide: from the to-do list, the calendar, a notification. The browser opens such a link without a login to
Home Assistant, so the page asks for none. Instead the link carries a signature, made with a secret of this installation, over the entry,
the guide, the language and the last day it is good for. The page holds the guide, a drawing and iRobot's public link, nothing private.

The last day moves once a week, so a link is good for 31 to 37 days. Home Assistant's own signed links carry the moment they were made: every
description would change each time it is worked out.

Links in a Markdown text are written as HTML with a `target`. Home Assistant's frontend takes over a plain link to its own address and shows
the overview instead of the page.

**Code:** `CareGuides`, `expiry_day`, `page_anchor` in [`care_guides.py`](../../custom_components/roomba_plus/care_guides.py).

## The to-do list shows what is due

An entry is open from "due" on, not from "soon". So the number beside the list is what there is to do now, and mostly none. The others
are listed as done, with their date. Ticking one off is the same as `maintenance_done`.

Replacing and cleaning are two entries. Whoever cleans the brush each week must not set its replacement back each time.

The description is Markdown, which the list shows and the edit dialog does not. A Classic robot has one more entry while a room has no name.

**Code:** `RoombaMaintenanceTodo` in [`todo.py`](../../custom_components/roomba_plus/todo.py).

## iRobot's links come from its catalogue

iRobot has two lists per model and language, which need no login: one of parts, with a guide and a shop link, and one of articles by
error. The part number is the one the robot counts under. Nothing of it is shown here, only linked. They are read once after the setup, and
without them only the links are missing.

The articles are called `Error 2`, `Charging Error 9` or `Start-Refuse 3`, not always written the same way (`Charging Error19`), so names are
compared without case and spaces.

**Seen on:** the lists for R980020 (100 articles) and G185020 (87).

**Code:** `parse_catalogue` in [`parts_catalog.py`](../../custom_components/roomba_plus/parts_catalog.py).

## The cloud's parts have numbers only

**Applies to:** Classic.

iRobot counts each part under an id and sends no name. The names are in its catalogue: every series has the same three
parts in the same order, filter, side brush, main brushes, with its own numbers. An unknown id still gets a sensor with
its number, only without a role.

Not every robot has every part. A bag is only due on a robot with a
[Clean Base](classic-robots.md#a-clean-base-is-known-by-its-firmware-or-part-number).

**Seen on:** i3+: a new side brush set id 36 to 0. i7+ and j9+: compared with the app's screen. The catalogue was read
for 40 models.

**Code:** `_CLASSIC_PART_SERIES`, `CONSUMABLE_ROLES` in [`const.py`](../../custom_components/roomba_plus/const.py).

## A Prime robot's parts count themselves

**Applies to:** Prime.

The cloud says how much is left of each part, so nothing is calculated here and the user's own intervals do not apply. Each part it
names gets a sensor. Which parts there are depends on the robot.

The ids have no names, and they differ from robot to robot: filter, main brush and mop pads are 72, 71 and 148 on
some and 68, 69 and 149 on others. The names were found by comparing the numbers with the app's screen. A part nobody has
found there keeps its number as its name. The newer app has names instead of numbers (`main_brush`, `side_brush`), and both are known.

| Id | What is known |
|---|---|
| 68 | the filter, only because nothing else was left over |
| 202, 212 | count pad washes: something to clean every 50, something to replace every 300. Not in the app's list. The app knows a washing roller and a basin, so the names say what to do and not to which part |

The unit comes with each part (`count_type`). `minutes` is shown in hours, as in the app. A unit nobody has seen
is left out.

**Tried before:** a fixed table of units by id. It would be wrong with the first robot that counts differently.

**Seen on:** four robots, compared with the app; 202 and 212 with the same limits on two accounts.

**Code:** `_KNOWN_PARTS`, `_PART_COUNT_UNITS`, `PrimeConsumablePartSensor` in [`sensor_prime.py`](../../custom_components/roomba_plus/sensor_prime.py).

### Zero means two things

On a part to replace, 0 remaining means used up. On a task (`maintenance`) it means just done, since the counter starts again when the job
is done. So a task at 0 is never due. Whether such a counter ever rises to say that a job is due, nobody has seen.

A part the dock says it cannot have is left out: 0 in `dock.cap`, not a missing one.

**Seen on:** one robot with 90 pad washes: the pad (212) had 210 left, the washing (202) 0, and the app showed nothing to do.

**Code:** `needs_attention`, `parts_the_robot_cannot_have` in [`prime_parts.py`](../../custom_components/roomba_plus/prime_parts.py).

---

[Development](README.md) · [Classic robots](classic-robots.md) · [Documentation home](../README.md)
