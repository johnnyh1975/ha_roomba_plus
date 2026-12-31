[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Maintenance

# Maintenance

How Roomba+ knows how long a part lasts, and which part a number of the cloud stands for.

**Applies to:** all robots. Each rule says which.

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| know where an interval comes from | [How long a part lasts](#how-long-a-part-lasts) |
| know what counts before the first change | [Counting starts today](#counting-starts-today) |
| know when a cleaning task is due | [Cleaning goes by the calendar](#cleaning-goes-by-the-calendar) |
| know which part an id is | [The cloud's parts have numbers only](#the-clouds-parts-have-numbers-only) |

More is still in the comments of [`maintenance_store.py`](../../custom_components/roomba_plus/maintenance_store.py) and [`maintenance_model.py`](../../custom_components/roomba_plus/maintenance_model.py).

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

## Cleaning goes by the calendar

Hair winds around a brush whether the robot ran three hours or ten, and iRobot gives these tasks in days too. With pets
the filter and brushes are due twice as often. For Prime robots iRobot has other intervals for some tasks.

The reminders are off until the user wants them, and then add their entities. The bin has none: iRobot says "after each
use", and a reminder after every mission would be noise.

**Code:** `CARE_TASKS`, `CareTask` in [`const.py`](../../custom_components/roomba_plus/const.py).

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

---

[Development](README.md) · [Classic robots](classic-robots.md) · [Documentation home](../README.md)
