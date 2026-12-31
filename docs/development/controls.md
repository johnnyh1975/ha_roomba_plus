[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Switches and buttons

# Switches and buttons

Which settings and commands get an entity, when it can be used, and how it knows what the robot does.

**Applies to:** all robots, unless a rule says otherwise. A switch for a schedule is explained in [Schedules](schedules.md).

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| add a setting | [Settings](#settings) |
| know when a dock control can be pressed | [The dock of a Prime robot](#the-dock-of-a-prime-robot) |
| know why an entity comes or goes by itself | [Entities that follow a list](#entities-that-follow-a-list) |
| change a button that starts a clean | [Buttons that start a clean](#buttons-that-start-a-clean) |

## Before you change something

| To change … | Where | Tests |
|---|---|---|
| a setting on Classic | `SETTING_SWITCHES`, `GentleModeSwitch` in [`switch.py`](../../custom_components/roomba_plus/switch.py) | `TestSettingSwitches`, `TestGentleModeAnswersToTwoNames` in [`test_switch.py`](../../tests/test_switch.py) |
| a setting on Prime | `PRIME_SETTING_SWITCHES`, `_capability_permits` in [`switch.py`](../../custom_components/roomba_plus/switch.py) | `TestPrimeSettingSwitches`, `TestSettingSwitchesGateOnTheDockToo`, `TestSettingSwitchesFollowKeyPresenceToo` in [`test_switch.py`](../../tests/test_switch.py) |
| the dock's controls | `PRIME_DOCK_COMMANDS`, `PrimeDockButton` in [`button_prime.py`](../../custom_components/roomba_plus/button_prime.py), `PrimePadDrySwitch` in [`switch.py`](../../custom_components/roomba_plus/switch.py) | `TestDockButtonAvailability`, `TestDockButtonLifecycle` in [`test_button_prime.py`](../../tests/test_button_prime.py) |
| a favorite's button | `build_prime_favorite_buttons` in [`button_prime.py`](../../custom_components/roomba_plus/button_prime.py), `FavoriteButton` in [`button.py`](../../custom_components/roomba_plus/button.py) | `TestFavouriteButtonsFollowTheList`, `TestBothFavouritePathsFilterByRobot` in [`test_button_prime.py`](../../tests/test_button_prime.py) |
| a maintenance button | `PART_RESETS`, `CLEANING_TASKS` in [`button.py`](../../custom_components/roomba_plus/button.py) | `TestMaintenanceResetButtons`, `TestButtonCreationIsGatedOnTheReportedPart` in [`test_button.py`](../../tests/test_button.py) |

## Settings

### A setting needs an ability and a key

Two questions, and both must pass. The [ability](prime-robots.md#unknown-is-not-absent) says what the hardware can do: unknown is yes, only 0 is no. The
key says what this robot lets anyone set: without it in the reported settings there is nothing to read, and the switch would
stay unavailable for good.

| A special case | |
|---|---|
| the ability is the dock's | drying is `dock.cap.pd`, washing the dock's too. The description names the dock's field, not the robot's |
| a high value means less | two passes: level 3 is a robot that knows one pass or decides itself. So 3 withholds the switch |
| there is no ability for it | charging to save energy. The app shows it to everybody, and a robot without it ignores it |

**Seen on:** a robot with `cap.suctionLvl` 4 and no `vacHigh`; one with `cap.autoevac` 1 and no `autoevacFreq`.

**Code:** `_capability_permits`, `PrimeSettingSwitchDescription` in [`switch.py`](../../custom_components/roomba_plus/switch.py).

### Accepted is not obeyed

A setting gets a switch when the robot was seen to take it and to report it back. That shows it was stored, not that it does something. A setting known to
do nothing gets none: a Prime robot stores [`schedHold`](schedules.md#classic-is-held-prime-is-switched-off) and ignores it.

An i3 took `vacHigh`, `carpetBoost` and `noPP` without an error and dropped them.

Some settings the app writes only together with others. Written alone they may be stored without effect. Washing and drying the pad are written one by
one.

**Seen on:** child lock, which the robot announces. For carpet boost on Prime only the storing is known.

**Code:** `PRIME_SETTING_SWITCHES`, `SETTING_SWITCHES` in [`switch.py`](../../custom_components/roomba_plus/switch.py).

### One setting can have two names

**Applies to:** Classic.

Gentle mode is `gentle` on an i7 and `gentleMode` on an S9+. The robot is asked for both, and is written to under the name it uses and in the form it reports, true or 1.

**Code:** `GentleModeSwitch` in [`switch.py`](../../custom_components/roomba_plus/switch.py).

### Some states are only remembered

**Applies to:** Prime.

No robot reports whether it is quiet at this moment. So the switch shows what was sent from here last, across a restart too, and does not
follow the app. All the more it must not change when the command did not get out: `_send_confirmed` waits for iRobot's server to acknowledge it and raises an error
otherwise.

Every command button sends the same way. A command that never left would look like one the robot ignored.

**Code:** `PrimeQuietHoursSwitch` in [`switch.py`](../../custom_components/roomba_plus/switch.py), `_send_confirmed` in [`vacuum.py`](../../custom_components/roomba_plus/vacuum.py).

## The dock of a Prime robot

**Applies to:** Prime.

### The dock has three states at once

| Field | About | Ready | At work |
|---|---|---|---|
| `state` | the dock and the bin, 300s | 301, 305, 355 | 302 and others |
| `pw_state` | washing the pad, 600s | 601 | 602, 603 |
| `pd_state` | drying the pad, 700s | 701, 703 | 702 |

Each control reads its own. To stop drying is the one control that is ready while something runs, at 702.

All are off during a mission, and with a dock error from 500 to 599. A field that is not reported leaves its control on.

**Tried before:** `state` for the drying switch. It holds 301 all the time, and the switch went off by itself.

**Seen on:** the app's own rules, `spec_dock_control_*.json`. Washing with a tank missing, which the app does not offer: the dock reported 671.

**Code:** `PRIME_DOCK_COMMANDS`, `PrimeDockButton` in [`button_prime.py`](../../custom_components/roomba_plus/button_prime.py), `PrimePadDrySwitch` in [`switch.py`](../../custom_components/roomba_plus/switch.py).

### More than the app offers, on purpose

The app locks all three controls as soon as the dock works. So drying cannot be stopped there. The robot does stop when asked, so
Roomba+ offers it. Do not align this with the app.

`flushsluice`, `flrefill` and `querydock` have no control: nobody could see whether they do anything. There is no command to stop washing.

The two buttons for drying are replaced by a switch. They work, and are off for new robots.

**Seen on:** `stoppaddry` sent during a drying, on a Combo.

**Code:** `PRIME_DOCK_COMMANDS`, `deprecated_by` in [`button_prime.py`](../../custom_components/roomba_plus/button_prime.py).

### Only a dock that has shown itself gets controls

`dock.known` false means that the robot has not recognised its dock, not that there is none. Then no controls are made, since nothing shows that they
would work. A robot on such an auto-empty dock was watched over 49 missions: it was emptied, and nothing in its state, settings or
timeline ever said so. The dock does it on its own.

**Tried before:** to go by whether the dock has ever reported on pads. No resting dock does, so all pad controls would have gone until the next
washing.

When controls are added later is in [Prime robots](prime-robots.md#a-docks-controls-are-added-never-removed).

**Code:** `build_prime_dock_buttons` in [`button_prime.py`](../../custom_components/roomba_plus/button_prime.py).

## Entities that follow a list

### Schedules and favorites come and go

**Applies to:** Prime.

The user adds and deletes them in the app. So after every reading of the list, new ones get an entity and missing ones lose it. Four rules:

1. **Known by the id**, not by name or content. The same schedule comes with its days in another order each time.
2. **Removed only after a successful reading.** An empty answer from a cloud that failed must not delete anything.
3. **What is removed is looked up in the registry**, not in a list of what this start has added. Otherwise one that went while Home Assistant was off
   stays for good.
4. **The registry is searched by the start of the unique id**, `roomba_plus_<robot>_favorite_`. A wrong one removes nothing, without an error.

**Code:** `_async_add_prime_schedule_switches` in [`switch.py`](../../custom_components/roomba_plus/switch.py), `async_setup_entry` in [`button.py`](../../custom_components/roomba_plus/button.py), `async_remove_stale_entities` in [`entity_cleanup.py`](../../custom_components/roomba_plus/entity_cleanup.py).

### A favorite belongs to the robot it names

The cloud sends the favorites of the whole account to every robot. One that names other robots only is left out. One that names none stays.

It is a button for each and no select, since pressing it runs something and leaves no state. It needs a unique id, or Home Assistant does not
register it and it cannot be renamed. On Prime its commands are read again with each press, so that an edit in the app counts.

**Seen on:** #80: "Vacuum Everywhere" on a Braava.

**Code:** `_raw_favorite_is_for` in [`prime_favorites.py`](../../custom_components/roomba_plus/prime_favorites.py), `PrimeFavoriteButton` in [`button_prime.py`](../../custom_components/roomba_plus/button_prime.py).

## Buttons that start a clean

### The zone button prefers the map in use, and does not insist

**Applies to:** Classic.

There is one select for each map. If rooms are chosen on several, the one on the map in use counts. If only another map has
a choice, that is taken.

**Tried before:** only the map in use. The room chosen on another floor was dropped, and the robot repeated its last command: the bedroom instead of
the hallway.

The command names no map version, since [an old one is refused](room-commands.md#the-version-must-be-the-one-the-robot-committed-to) and none is not.

On a 900 there is no such button: it takes no rooms and would clean everything.

**Code:** `pick_zone_selection`, `SmartZoneButton` in [`button.py`](../../custom_components/roomba_plus/button.py).

### "Repeat last mission" asks two sources

A Classic robot reports its last command with the rooms. It is sent again, with a fresh map version. A Prime robot reports it without them. So the
rooms come from the newest mission in the history that says what it was asked to clean. If it cannot be told whether a number was a zone or a room, the button
says so and does nothing.

**Code:** `RepeatLastMissionButton` in [`button.py`](../../custom_components/roomba_plus/button.py), `PrimeRepeatMissionButton` in [`button_prime.py`](../../custom_components/roomba_plus/button_prime.py).

---

[Development](README.md) · [Prime robots](prime-robots.md) · [Actions](actions.md) · [Documentation home](../README.md)
