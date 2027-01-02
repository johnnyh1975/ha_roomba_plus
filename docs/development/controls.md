[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Switches, selects and buttons

# Switches, selects and buttons

Which settings and commands get an entity, when it can be used, and how it knows what the robot does.

**Applies to:** all robots, unless a rule says otherwise. A switch for a schedule is explained in [Schedules](schedules.md).

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| add a setting | [Settings](#settings) |
| change what a select offers | [Selects](#selects) |
| know when a dock control can be pressed | [The dock of a Prime robot](#the-dock-of-a-prime-robot) |
| know why an entity comes or goes by itself | [Entities that follow a list](#entities-that-follow-a-list) |
| change a button that starts a clean | [Buttons that start a clean](#buttons-that-start-a-clean) |

## Before you change something

| To change … | Where | Tests |
|---|---|---|
| a setting on Classic | `SETTING_SWITCHES`, `GentleModeSwitch` in [`switch.py`](../../custom_components/roomba_plus/switch.py) | `TestSettingSwitches`, `TestGentleModeAnswersToTwoNames` in [`test_switch.py`](../../tests/test_switch.py) |
| a setting on Prime | `PRIME_SETTING_SWITCHES`, `_capability_permits` in [`switch.py`](../../custom_components/roomba_plus/switch.py) | `TestPrimeSettingSwitches`, `TestSettingSwitchesGateOnTheDockToo`, `TestSettingSwitchesFollowKeyPresenceToo` in [`test_switch.py`](../../tests/test_switch.py) |
| the dock's controls | `PRIME_DOCK_COMMANDS`, `PrimeDockButton` in [`button_prime.py`](../../custom_components/roomba_plus/button_prime.py), `PrimePadDrySwitch` in [`switch.py`](../../custom_components/roomba_plus/switch.py) | `TestDockButtonAvailability`, `TestDockButtonLifecycle` in [`test_button_prime.py`](../../tests/test_button_prime.py) |
| the options of a Prime select | the tables and `_autoevac_options`, `_sku_narrowed`, `_pad_wash_heat_options` in [`select_prime.py`](../../custom_components/roomba_plus/select_prime.py) | `TestTheValueSetsMatchTheDartEnums`, `TestOptionListsNarrowByProductMode`, `TestLabelsMustBeTheVendorsWordsNotOurs` in [`test_select_prime.py`](../../tests/test_select_prime.py) |
| what a start takes along | `PrimeCleaningModeSelect`, `PrimeSuctionLevelSelect`, `PrimePadWetnessSelect` in [`select_prime.py`](../../custom_components/roomba_plus/select_prime.py) | `TestThePickHoldsUntilTheRobotStartsAgain`, `TestThePadWetnessIsAStartPick` in [`test_select_prime.py`](../../tests/test_select_prime.py) |
| the list of rooms and zones | `PrimeZoneSelect` in [`select_prime.py`](../../custom_components/roomba_plus/select_prime.py), `CloudSmartZoneSelect` in [`select.py`](../../custom_components/roomba_plus/select.py) | `TestZoneLoading`, `TestTheZoneListIsReadWhenAMapChanges` in [`test_select_prime.py`](../../tests/test_select_prime.py), [`test_select.py`](../../tests/test_select.py) |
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

## Selects

### The values are iRobot's, and so are their names

**Applies to:** Prime.

Each table of values is one of the app's own lists, and `VENDOR_ENUM_SOURCES` names it. `scripts/check_vendor_value_tables.py`
compares them. A value the app knows and shows nowhere is in `VENDOR_VALUES_NOT_OFFERED`, with the reason.

The app shows some models fewer values than its lists hold. Our select offers them all, because a robot can have a value its own app does not
show. A value outside the table is shown as the number it is.

| The list gets shorter by | For | Unknown means |
|---|---|---|
| the robot's ability, `cap.autoevac` | how often the bin is emptied | all |
| the dock's ability, `dock.cap.pw` | heat of the water: none below 2, no high heat below 3 | all |
| the robot's count, `cap.suctionLvl`, `cap.ppWetLvl` | suction and wetness, from 1 up | all |
| the model, by its part number | three intervals, only where two sources of the app agree | all |

A list without a choice makes no select. A value left out by mistake cannot be seen by anyone, one too many is refused by the
robot. So in doubt it is offered.

**Tried before:** own names. "Standard, medium, high" for when the pad is washed was read as heat.

**Seen on:** a 515 with an interval that belongs to another model; the app showed "not set". A 405 whose app shows
0, 1 and 2 for emptying, as its ability says, and not the list for its model.

**Code:** the tables in [`select_prime.py`](../../custom_components/roomba_plus/select_prime.py).

### When the pad is washed has two scales in one field

**Applies to:** Prime.

`pwReturn` says when the robot goes to the dock to have its pad washed:

| Value | When |
|---|---|
| 0, 1, 2 | after each room, by time (`pwTimeInterval`), by area (`pwAreaInterval`) |
| 100 | before and after a mission |
| 101 | as 100, and whenever the tank is filled |
| 102 | as 101, and between rooms |

It is one entity, because it is one field. The app shows some homes only the upper values and others only areas.

On one 405 the upper values do not work: with 100 and with 101 the robot started, went back to have its pad washed, and started again, until it was
stopped. With 2 it cleaned. When a robot keeps going back to its dock while it mops, look at this value. Nothing known
tells such a robot from others, so all values are offered.

**Code:** `PAD_WASH_RETURN_MODES` in [`select_prime.py`](../../custom_components/roomba_plus/select_prime.py).

### What a start takes along is not a setting

Cleaning mode, suction level and pad wetness go with a start, as in iRobot's app. Nothing is written to the robot when one is picked.

- A pick holds until the robot starts again, from anywhere, and across a restart of Home Assistant.
- Without a pick the select shows what the last `start` had. Other commands, such as drying the pad, carry a mode too and do not
  count.
- The state of the robot is no source: it reports 6 for vacuuming and mopping, and for a wash of the pad as well.
- The modes offered are those in `cap.oMode`, and the one the robot has just used. An action with another one is refused,
  and a stored pick the robot cannot do is not shown and not sent.

**Tried before:** writing the level to the robot's settings. It came back one step higher. And letting the last start
win over the pick: the pick jumped back at once.

**Code:** `PrimeCleaningModeSelect`, `PrimeSuctionLevelSelect`, `PrimePadWetnessSelect` in [`select_prime.py`](../../custom_components/roomba_plus/select_prime.py).

### Two values in one message

**Applies to:** Classic.

The robot reads the two halves of a setting together and drops a message with only one: `noAutoPasses` with `twoPass`,
`carpetBoost` with `vacHigh`. So both are sent with `set_preferences()`.

| | `carpetBoost` | `vacHigh` |
|---|---|---|
| automatic | true | false |
| performance | false | true |
| eco | false | false |

**Seen on:** an i3; the same is in the firmware of two families.

**Code:** `_select_cleaning_passes`, `_select_carpet_boost` in [`select.py`](../../custom_components/roomba_plus/select.py).

### The list of rooms follows the map

**Applies to:** the select for rooms and zones on Prime.

The rooms and zones of all maps are in one list. An id holds its map, so one select is enough. Two rooms with the same name get
their floor behind it. The one chosen is kept by its id, as its name in the list can change.

The list comes from the cloud. It is read at the start, when the names of the rooms arrive with the map picture, when a map has a new
version, and at least every 15 minutes. Not with each message: a cleaning robot sends one every few seconds.

A room on a floor where the robot is not would end in error 69. The attributes say which floor each room and the robot is on,
and whether the robot says so now or said so last. The start is [not refused](room-commands.md#the-wrong-floor-is-a-warning-not-a-refusal).

On Classic there is one select for each map, because its ids do not hold the map. Without an account the ids come from the robot's
schedules and last command, and the user is asked for names. With an account never, not even while the cloud has not answered yet.

**Tried before:** `async_update()`, which Home Assistant does not call for these entities. The list stayed empty.

**Code:** `PrimeZoneSelect` in [`select_prime.py`](../../custom_components/roomba_plus/select_prime.py), `SmartZoneSelect`, `CloudSmartZoneSelect` in [`select.py`](../../custom_components/roomba_plus/select.py).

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

A Classic robot reports its last command with the rooms. It is sent again, with a fresh map version. After a stop or a dock that is
the command of the mission before, or what the newest mission in the store says of itself. A Prime robot reports it without them. So the
rooms come from the newest mission in the history that says what it was asked to clean. If it cannot be told whether a number was a zone or a room, the button
says so and does nothing.

**Code:** `RepeatLastMissionButton` in [`button.py`](../../custom_components/roomba_plus/button.py), `PrimeRepeatMissionButton` in [`button_prime.py`](../../custom_components/roomba_plus/button_prime.py).

---

[Development](README.md) · [Prime robots](prime-robots.md) · [Actions](actions.md) · [Documentation home](../README.md)
