[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Learned figures

# Learned figures

What Roomba+ learns about one robot, and how it makes a judgement of it: the state of the battery, the trend, the health of robot and
connection.

**Applies to:** Classic, unless a rule says otherwise.

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| judge a new figure | [A robot is compared with itself](#a-robot-is-compared-with-itself) |
| know why the battery shows no end date | [The battery](#the-battery) |
| know what the two scores are made of | [The two scores](#the-two-scores) |

What is learned is in one store per robot ([`robot_profile_store.py`](../../custom_components/roomba_plus/robot_profile_store.py)). The action
`reset_robot_profile` empties it, for example after a move. The missions stay.

## Before you change something

| To change … | Function | Tests |
|---|---|---|
| when a trend counts | `health_score_trend`, `_reference_scores` in [`robot_profile_store.py`](../../custom_components/roomba_plus/robot_profile_store.py) | [`test_robot_profile_store.py`](../../tests/test_robot_profile_store.py) |
| the health of the robot | `compute_health_score` in [`robot_profile_store.py`](../../custom_components/roomba_plus/robot_profile_store.py) | [`test_robot_profile_store.py`](../../tests/test_robot_profile_store.py) |
| the health of the connection | `_compute_integration_health` in [`sensor_helpers.py`](../../custom_components/roomba_plus/sensor_helpers.py) | `TestComputeIntegrationHealth` in [`test_repairs.py`](../../tests/test_repairs.py) |
| capacity and end of the battery | `_battery_capacity_retention`, `_estimated_battery_eol` in [`sensor_helpers.py`](../../custom_components/roomba_plus/sensor_helpers.py) | [`test_sensor_helpers.py`](../../tests/test_sensor_helpers.py) |
| the Wi-Fi figures | `_raw_wifi_quality_pct` in [`sensor_helpers.py`](../../custom_components/roomba_plus/sensor_helpers.py) | [`test_sensor_helpers.py`](../../tests/test_sensor_helpers.py) |

## A robot is compared with itself

Homes and robots differ too much for one limit. So a figure is held against what this robot did before, and only once there is enough of
it:

| Figure | Enough is |
|---|---|
| how well it covers the floor | 20 missions |
| how often it had to find its place again | 15 missions |
| the noise of the battery's capacity | 10 readings |
| its heading in the dock | 5 dockings that agree within 5 degrees |
| the trend of its health | 14 days before the stretch that is judged |
| a sensor of the home against the dirt found | 30 missions |

The numbers are estimates. Until then there is no judgement, or one with a wide fixed limit.

How often a robot had to find its place again is given as a rank among its last 60 missions, 0 to 100, and not as a judgement. Many robots
have 0 nearly every time, and any multiple of nearly nothing is nearly nothing. 0 on such a robot is in the middle, as
equal values share their rank. The rank says that something is unusual, not by how much.

A heading is an angle: the mean of 359 and 1 degree is 0, not 180. So sines and cosines are added up. Only undisturbed dockings
count.

**Tried before:** an alarm at three times the usual number. It never came, or at the first event.

**Code:** `reloc_percentile_rank`, `update_dock_theta_baseline`, `coverage_ratio` in [`robot_profile_store.py`](../../custom_components/roomba_plus/robot_profile_store.py).

### A decline must not hide in its own past

The trend compares the last 14 days with the days before. Between the two lies a gap, up to the 30th day, that counts for
neither. A slow decline would otherwise be part of what it is compared with.

It counts from twice this robot's usual spread on.

**Tried before:** the mean of all days, which sank along; then no gap: a fall from 90 to 60 in 25 days was "stable".

**Code:** `_reference_scores`, `health_score_trend` in [`robot_profile_store.py`](../../custom_components/roomba_plus/robot_profile_store.py).

## The robot's counters are read in one place

`robot_counters.py` reads what the robot has counted in its life: `RunCounters` (hours, area, stuck, lifted), `MissionCounts`,
`BatteryCounters`, `ContactCounters`, `RestartCounters`, `NavigationCounters`, and `MissionTracking` for the last mission. Each has
`of(state)`. A counter the robot does not send is None, and a sensor for it is not made; 0 is a count. Some firmware sends counters
as text, which is read as a number. A message has only what changed, so a count at the start and the end of a mission is read from the
whole state (`merged_top_level`).

**Code:** [`robot_counters.py`](../../custom_components/roomba_plus/robot_counters.py).

## The battery

### Its capacity is held against its own first reading

Not against iRobot's figure, so another make of battery is right too. The first reading is taken at 95 % charge or more, and a battery reset
clears it. iRobot's figure stands in until then.

**Seen on:** 436 mAh, taken at a low charge from the old battery. The new one showed 573 %.

**Code:** `_battery_capacity_retention` in [`sensor_helpers.py`](../../custom_components/roomba_plus/sensor_helpers.py), `record_estcap_if_needed`, `reset_battery` in [`maintenance_store.py`](../../custom_components/roomba_plus/maintenance_store.py).

### Noise is not wear

The capacity a robot reports goes up and down by 10 to 15 mAh. The end of the battery, at 65 %, is only worked out when the
loss is more than twice what this robot's noise can explain. The step to a new battery is no noise and is left out. More than 10,000 charges
to go is a sign that the calculation broke down, and not shown.

**Seen on:** a nearly new i7+ battery with 354 years to go.

**Code:** `_estimated_battery_eol` in [`sensor_helpers.py`](../../custom_components/roomba_plus/sensor_helpers.py), `degradation_rate_is_significant`, `forget_battery_readings` in [`robot_profile_store.py`](../../custom_components/roomba_plus/robot_profile_store.py).

### Energy only goes up

It is worked out from capacity, voltage and charges, and the capacity can fall. The energy dashboard would take a lower value for
a new meter. So the highest value is kept, and stored with every rise.

**Code:** `_total_energy_consumed_kwh` in [`sensor_helpers.py`](../../custom_components/roomba_plus/sensor_helpers.py).

## Wi-Fi: the first number is the strongest

`wlBars` holds five shares of a mission: index 0 is the time with four bars, index 4 the time with none. The quality is the
mean number of bars over the missions, as a percentage. The weakest seen is an attribute: a short gap says nothing about the
quality.

**Tried before:** the other way round: 3.5 % for a robot with a good connection.

**Seen on:** the cloud's `startEndWlBars` beside it: 4/4 with [100, 0, 0, 0, 0], 1/1 with [0, 0, 0, 100, 0]. A j9+ with a mean of
−54 dBm and 80 to 100 % of each mission in index 0.

**Code:** `_raw_wifi_quality_pct`, `_raw_wifi_floor`, `WL_BARS_MAX` in [`sensor_helpers.py`](../../custom_components/roomba_plus/sensor_helpers.py).

## The two scores

**The robot's health** is a mean of what is known, 0 to 100. With fewer than three of these there is none:

| | Weight | 100 points | 0 points |
|---|---|---|---|
| capacity of the battery | 25 | 100 % | 50 % |
| coverage against its own usual | 20 | as usual or better | half |
| cleaning speed | 20 | improving; stable is 80 | declining is 40 |
| unusual missions in a row | 20 | none | three or more is 10 |
| missions in which it got stuck | 15 | 5 % or less | 30 % |

The lowest is named if it is under 60.

**The connection's health** starts at 100 and loses points:

| | |
|---|---|
| each open notice of this robot | 20, at most 60 |
| no message for more than a day | 20 |
| a mission the robot ran is not in the cloud's archive after two days | 20 |

The age of the newest mission in the archive does not count: it also grows while nobody cleans.

**Tried before:** that age. A 980 that had rested for 17 days was told to check its password.

**Code:** `compute_health_score` in [`robot_profile_store.py`](../../custom_components/roomba_plus/robot_profile_store.py), `_compute_integration_health`, `_first_unreported_end` in [`sensor_helpers.py`](../../custom_components/roomba_plus/sensor_helpers.py).

---

[Development](README.md) · [Sensors](sensors.md) · [Maintenance](maintenance.md) · [Documentation home](../README.md)
