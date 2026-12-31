[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Sensors

# Sensors

What holds for every sensor: when it exists, what it shows without a value, and what makes it change.

**Applies to:** Classic, unless a rule says otherwise. What the values of a Prime robot mean is in
[Prime robots](prime-robots.md#what-the-values-mean).

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| add a sensor | [Does it exist, and what does it show?](#does-it-exist-and-what-does-it-show) |
| know why a sensor is behind | [What makes a sensor change](#what-makes-a-sensor-change) |
| know why a figure is not the robot's own | [Lifetime figures](#lifetime-figures) |

Most sensors are an entry in `SENSORS`, a list of `RoombaSensorDescription`, and one class shows them all.

## Before you change something

| To change … | Where | Tests |
|---|---|---|
| a sensor of the list | `SENSORS` in [`sensor_core.py`](../../custom_components/roomba_plus/sensor_core.py), its function in [`sensor_helpers.py`](../../custom_components/roomba_plus/sensor_helpers.py) | [`test_sensor_core.py`](../../tests/test_sensor_core.py), [`test_sensor_helpers.py`](../../tests/test_sensor_helpers.py), [`test_entity_values.py`](../../tests/test_entity_values.py) |
| what wakes a sensor | `new_state_filter`, `_MISSION_STORE_SENSORS`, `_MIDNIGHT_SENSORS` in [`sensor_core.py`](../../custom_components/roomba_plus/sensor_core.py) | `TestMissionStoreSensorsRefreshOnTheStore`, `TestRoombaSensorCountdownTick` in [`test_sensor_core.py`](../../tests/test_sensor_core.py) |
| what outlives a restart | `_KEPT_ACROSS_RESTARTS` in [`sensor_core.py`](../../custom_components/roomba_plus/sensor_core.py) | `TestLifetimeCountersSurviveARestart` in [`test_sensor_core.py`](../../tests/test_sensor_core.py) |
| the kind of a figure | `SENSORS` in [`sensor_core.py`](../../custom_components/roomba_plus/sensor_core.py) | `TestCountsAreNotMeasurements`, `TestAreaSensorsCanBeConverted` in [`test_sensor_core.py`](../../tests/test_sensor_core.py) |

## Does it exist, and what does it show?

### No value is unknown, not unavailable

"Unavailable" says that the robot cannot be reached. "Unknown" says that there is no value now.

| The value … | then |
|---|---|
| will never come from this robot | `filter_fn` is false, and the sensor is not made |
| is not there yet: no mission, no error, never cleaned | the function returns None: unknown |
| belongs to one state of the robot and comes back with it, such as the time until it has charged | `available_fn` |

`filter_fn` asks for the field the sensor reads, and not for an ability. An R980040 has the ability to report positions
(`cap.pose` 1) and sends no `mssnNavStats`. Where `pose_claimed` is asked, it stands for "not a 600", and the sensor needs no
position.

**Tried before:** `available_fn` for all of them. A new installation showed 13 entities as unavailable, and tools that look for
orphaned entities listed them.

**Code:** `RoombaSensorDescription` in [`sensor_core.py`](../../custom_components/roomba_plus/sensor_core.py).

### A Prime sensor is on a list

`filter_fn` reads the state of a Classic robot, which a Prime robot does not have. So the shared sensors a Prime robot gets are named, in three lists:

| List | Its sensors |
|---|---|
| `_PRIME_MISSION_SENSOR_KEYS` | read the stored missions only. They are always made |
| `_PRIME_SHADOW_SENSOR_FIELDS` | read a field Classic and Prime robots call the same. Each is made when its field has arrived, and stays |
| `_PRIME_MAINTENANCE_SENSOR_KEYS` | read what the user has recorded |

Left out on purpose: `problem_zone`, `consecutive_clean_skips` and `dock_charge_aborts`. For the first two a Prime robot gives nothing to
count, and a 0 would look like a fact. The third has another name in the app (`aborts`, not `nAborts`), and nobody knows whether it means the
same.

**Code:** `_add_prime_mission_sensors`, `_add_prime_shared_sensors` in [`sensor.py`](../../custom_components/roomba_plus/sensor.py).

### Sensors per room and part come later

Rooms, zones and parts are known only when the cloud has named them, which can be after the setup. So their sensors are made from a
listener, each once. On Prime the names arrive when a map is read, not with a message, and that is what is listened to.

A room sensor is known by map and region, since [two maps use the same ids](missions.md#a-room-id-belongs-to-its-map). They are off by
default: four maps would be dozens of entities.

**Code:** `async_setup_entry`, `_add_discovered_parts` in [`sensor.py`](../../custom_components/roomba_plus/sensor.py).

### A count is not a measurement

`MEASUREMENT` tells Home Assistant that the value moves evenly, and it draws lines between the points: a streak of 9.9 days.
A count is `TOTAL`. A prediction has no state class, nor has a value that is a new one with each mission: their
statistics would mean nothing.

An area has the device class `AREA`, or Home Assistant cannot change it into square feet. The user's setting in Home Assistant
decides, not the one in iRobot's app.

**Code:** `SENSORS` in [`sensor_core.py`](../../custom_components/roomba_plus/sensor_core.py).

## What makes a sensor change

### Not every change is a message of the robot

A sensor is written when a message holds one of its fields (`new_state_filter`). Some values change without one:

| The value | is written |
|---|---|
| comes from the stored missions | when a mission has been stored, `EVENT_MISSION_COMPLETED`. The message that ends the mission comes before the record is there |
| counts minutes until something | every 60 seconds. The robot sends the point in time and then nothing for as long as it charges |
| depends on today's date | at midnight, local time: area cleaned today, streak, age of the battery |
| is the next full hour that suits | every full hour |

**Seen on:** two missions in a row, the first of which was never shown; "cleaned today" with yesterday's figure in the morning; a
streak of 13 that did not go to 0 on a day off. An i3 sent the end of charging with every `charge` and 0 with every other phase; the point in time
itself did not move.

**Code:** `async_added_to_hass` of `RoombaSensor` in [`sensor_core.py`](../../custom_components/roomba_plus/sensor_core.py).

### A lifetime count outlives a restart

A 600 sends its lifetime counts with a mission only, not when Home Assistant connects. Until then the sensor shows the count from
before the restart. It is still right, because it only changes while the robot runs. Nothing that is true for a moment only is kept, such as the
battery level.

**Code:** `_KEPT_ACROSS_RESTARTS` in [`sensor_core.py`](../../custom_components/roomba_plus/sensor_core.py).

## Lifetime figures

### The larger of two areas is shown

The robot's own area counter can stand still for months while its other counters go on. Why is not known. The sum of all
missions in the archive has gaps: it starts with the account. Neither can be too high, so the larger one is shown, and the
attributes have the robot's own and since when it has not moved.

The archive's sum is counted on with each mission and not added up from the records, because the oldest records are dropped.

The robot counts in [units of 100 square feet](classic-robots.md#the-cleaned-area-counts-in-hundreds), the archive in square feet.

**Seen on:** a 980 whose counter went from 175 to 176 m² in months.

**Code:** `SENSORS` in [`sensor_core.py`](../../custom_components/roomba_plus/sensor_core.py), `cumulative_sqft` in [`mission_archive.py`](../../custom_components/roomba_plus/mission_archive.py).

### Battery cycles are in two places

A 900 counts them by type of battery, `nLithChrg` and `nNimhChrg`, and after a change to the other type both count. The i and s series
have them in `batInfo.cCount`. Their `nAvail` is something else.

**Code:** `SENSORS` in [`sensor_core.py`](../../custom_components/roomba_plus/sensor_core.py).

### How well it tracked is known half an hour later

`bbnav.aMtrack` is the `mTrk` of the last mission, and it comes about half an hour after `mssnNavStats` has it. It says how well
the robot knew where it was. The sensor's key still speaks of landmarks.

**Seen on:** every recording of an i, j or m robot.

---

[Development](README.md) · [Classic robots](classic-robots.md) · [Maintenance](maintenance.md) · [Documentation home](../README.md)
