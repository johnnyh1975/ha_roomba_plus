[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › What a robot can do

# What a robot can do

One place decides what a robot can do, from what it reports. Everybody else asks there.

**Applies to:** all robots, unless a rule says otherwise. Which signals can be trusted is in
[Classic robots](classic-robots.md#what-a-robot-can-do).

## Before you change something

| To change … | Function | Tests |
|---|---|---|
| what a signal means | `compute` in [`capabilities.py`](../../custom_components/roomba_plus/capabilities.py); a new signal also in `SIGNAL_KEYS` | [`test_capabilities.py`](../../tests/test_capabilities.py) |
| when the action for areas is offered | `clean_area_offer` in [`capabilities.py`](../../custom_components/roomba_plus/capabilities.py) | [`test_capabilities.py`](../../tests/test_capabilities.py) |
| what happens when a new version sorts a robot differently | `MIGRATIONS` in [`capabilities.py`](../../custom_components/roomba_plus/capabilities.py) | [`test_capabilities.py`](../../tests/test_capabilities.py) |

## One answer for the entity and the diagnostics

`compute` gives a `RobotCapabilities`, and that also answers questions made of several signals, with the reason. So the entity that is
missing and the diagnostics that explain why say the same.

**Tried before:** a decision at each place that needed it. The conditions for `vacuum.clean_area` stood in three places, in two orders.

**Code:** `RobotCapabilities`, `clean_area_offer` in [`capabilities.py`](../../custom_components/roomba_plus/capabilities.py).

## The parts are read in one place

A block of the state has short keys, some firmware sends `null` where another sends nothing, and a Prime robot has the same blocks
in its shadows. `robot_parts.py` reads each once: `Abilities` (`cap`), `RobotDock`, `Bin`, `MopTank`, `PadWetness`, `Battery` and
`WifiSignal`. Each has `of(state)`, for the state of a Classic robot and for one shadow of a Prime robot, and None where the robot
does not say something: that is never a "no". Only a dock's state tells the two apart, since its sensor shows them differently.
The repository checks refuse the keys of the mop and the battery elsewhere.

**Seen on:** recordings of 28 robots. Docks that are not recognised send `null` for their firmware, part number and state.

**Code:** [`robot_parts.py`](../../custom_components/roomba_plus/robot_parts.py).

## The settings are read in one place

`robot_settings.py` reads what is set on the robot, from the state of a Classic robot or the `rw-settings` of a Prime robot: passes,
suction, the hold of all schedules and how far the lanes of a Braava overlap. Passes and suction are two values each, and the second counts only where the first
leaves it open:

| Setting | Values | Meaning |
|---|---|---|
| Passes | `noAutoPasses` off | the robot decides, whatever `twoPass` says |
| | `noAutoPasses` on | one pass, or two with `twoPass` |
| Suction | `carpetBoost` on | more on carpet, whatever `vacHigh` says |
| | `carpetBoost` off | eco, or performance with `vacHigh` |

Where the value that counts is missing, the setting is unknown. Both values are always sent together, since the robot drops one that comes alone.

What a command or a schedule says about its rooms is a `CleanSettings` ([Missions](missions.md)).

**Code:** `RobotSettings` in [`robot_settings.py`](../../custom_components/roomba_plus/robot_settings.py).

## What setup decided stays until a reload

The answer follows every message that carries one of the signals. But which platforms and entities there are was decided at setup. The
diagnostics name the difference (`changed_since_setup`).

Two signals often come late, and the entry is then reloaded once:

| | When |
|---|---|
| the robot has saved its first map | once per start of Home Assistant: a robot may report it late every time |
| the dock answers as a Clean Base | after 15 minutes on the dock without a mission. It answers when it empties the bin, and that is before the mission is over and the cloud was asked for it |

That a dock has once answered as a Clean Base is stored.

**Tried before:** a reload at once. The running mission was reported as started a second time.

**Code:** `make_classic_listener`, `CLEAN_BASE_RELOAD_QUIET_SEC` in [`capabilities.py`](../../custom_components/roomba_plus/capabilities.py).

## A robot sorted differently is a migration

What was decided is stored at each setup. If a new version decides something else, a step for that change runs once. An R6 or R11, for
example, no longer has the profile of a 900: its battery's capacity was scaled, so what was learned from it is forgotten.

**Code:** `async_check_classification`, `CapabilityStore`, `MIGRATIONS` in [`capabilities.py`](../../custom_components/roomba_plus/capabilities.py).

---

[Development](README.md) · [Classic robots](classic-robots.md) · [Prime robots](prime-robots.md) · [Documentation home](../README.md)
