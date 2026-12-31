[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Notices and events

# Notices and events

When Roomba+ puts a notice under Repairs, when it only fires an event, and how neither comes twice.

**Applies to:** all robots, unless a rule says otherwise.

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| add a check | [A notice asks for something](#a-notice-asks-for-something) |
| know why an event did not come | [An event comes once](#an-event-comes-once) |
| know why a notice about the contacts came | [Contacts and battery](#contacts-and-battery) |

## Before you change something

| To change … | Function | Tests |
|---|---|---|
| when an event fires again | `_fire_once`, `_disarm` in [`repairs.py`](../../custom_components/roomba_plus/repairs.py) | `TestEventsStayFiredOverARestart` in [`test_repairs.py`](../../tests/test_repairs.py) |
| a dialog | `_FixFlow`, `async_create_fix_flow` in [`repairs.py`](../../custom_components/roomba_plus/repairs.py) | `TestFixFlowRouting`, `TestADialogOpenedInHomeAssistantShowsItsForm` in [`test_repairs.py`](../../tests/test_repairs.py) |
| the notice about changed furniture | `async_check_furniture_change` in [`repairs.py`](../../custom_components/roomba_plus/repairs.py) | `TestFurnitureChange` in [`test_repairs.py`](../../tests/test_repairs.py) |
| the notices about the contacts | `async_check_battery_contact_issue`, `async_check_dock_health` in [`repairs.py`](../../custom_components/roomba_plus/repairs.py) | `TestBatteryContactIssue`, `TestDockHealthLooksAtWhatIsRisingNow` in [`test_repairs.py`](../../tests/test_repairs.py) |
| which errors come back often | `async_check_error_recurrence` in [`repairs.py`](../../custom_components/roomba_plus/repairs.py) | `TestErrorRecurrence`, `TestErrorRecurrenceArchivePreferred` in [`test_repairs.py`](../../tests/test_repairs.py) |
| the notice about the built-in integration | `async_check_core_roomba_conflict` in [`repairs.py`](../../custom_components/roomba_plus/repairs.py) | `TestTheSharedLibraryConflictIsAnnounced`, `TestTheBuiltInRoombaFromHomeAssistant2026_11` in [`test_repairs.py`](../../tests/test_repairs.py) |

## A notice asks for something

A notice stays until somebody acts. So it is for what a person can do something about: name rooms, clean contacts, press a
button. The rest is an event, for the logbook and for automations:

| Notice | Event |
|---|---|
| new rooms without a name, furniture that moved, zones only the cloud knows | an error that comes back three times in 30 days |
| worn contacts, a part counter that was reset | missions cancelled three times in 30 days |
| a map that has been updated for too long | a map update that takes longer than usual |
| the built-in Roomba integration beside Roomba+ | a cloud that cannot be reached, the robot often stuck at the same time |

A login that iRobot rejects gets neither. Home Assistant asks for the password itself, and two notices for one cause would be
one too many.

What Roomba+ no longer raises is deleted at setup, for all robots. Home Assistant would keep it for good. It is
found by its text (`translation_key`), since some of the ids contained a room or a cell.

**Code:** `async_check_cloud_stale`, `async_check_map_retrain_workflow`, `async_cleanup_removed_repairs` in [`repairs.py`](../../custom_components/roomba_plus/repairs.py).

### It says which robot, and gives numbers

With several robots, a notice without a name is a riddle. The name is in the text, the entry's id is in the notice's id, and
a check only touches notices of its own robot. A value in a text is a number, never an English half sentence: the text
around it is translated.

**Tried before:** the id of a map cell alone. The check of one robot deleted the notices of another.

**Code:** `furniture_issue_prefix`, `_smberr_text` in [`repairs.py`](../../custom_components/roomba_plus/repairs.py).

### A dialog opens empty

Home Assistant shows only the step `init`, any other closes the dialog as "repaired". It also opens it with the notice's id as the
input, which looks like an answer. So the first call always shows the form.

A label for a field comes from the translations, and a field for a zone has a name nobody can translate. Home Assistant shows no
label then, so the number stands inside the field. Up to 15 zones get a field each. Above that there is one
box for lines such as `17=Kitchen`, also with commas.

**Tried before:** one box for all, filled with `17=`, `20=`. It read like a result and not like a form.

**Code:** `_FixFlow`, `SmartZoneNamingRepairFlow` in [`repairs.py`](../../custom_components/roomba_plus/repairs.py).

## An event comes once

The checks run after each mission or message, and what they look for lasts. So an event fires when it starts to be true, and
again only after it was false, or when it is about something else, such as another place. What was fired is stored: most
checks read old missions, and would fire again after each restart.

If a check cannot say anything, because a store is missing, it leaves this as it is.

**Code:** `_fire_once`, `async_load_event_latches` in [`repairs.py`](../../custom_components/roomba_plus/repairs.py).

### Every event is an entity too

A user who is not an administrator cannot listen to an integration's own events: Home Assistant only lets its own kinds through. A
dashboard opened by such a user would never hear of the end of a mission. So each event also changes an event entity, with the same
data. Both stay, since automations use both.

Kinds that answer one question share an entity, such as whether the robot did as it was told. An entity for each way a mission can end would
split the one question a card asks.

**Code:** `_MOMENTS`, `_GROUPED_MOMENTS` in [`event.py`](../../custom_components/roomba_plus/event.py).

### A device trigger is offered only where it can fire

The automation editor lists a trigger when the robot has the entity it watches. One without an entity would be saved, loaded and never fire.
An automation that already has such a trigger still loads, and an unknown kind is a line in the log, not an error.

The triggers compare what the sensors report (`running`, `charging`), not the words shown for it. These are no new events:

- a robot that carries on after a recharge or after emptying its bin
- a docked robot that drops from 100 to 99 percent and charges again
- anything that was so before a restart of Home Assistant

**Tried before:** the words shown. Four triggers never fired, and nothing said so.

**Code:** `_TRIGGER_ENTITY_KEYS`, `_trigger_can_fire`, `async_attach_trigger` in [`device_trigger.py`](../../custom_components/roomba_plus/device_trigger.py).

### What comes back is counted in the archive first

The archive of the cloud also holds missions that failed before they began to clean. The robot's own messages gave no record of
those. The two are not added up: most missions are in both. If the archive has nothing from the last 30 days, the
cloud was probably away, and the stored missions count.

**Seen on:** three weeks of error 216, of which no mission was stored.

**Code:** `async_check_error_recurrence`, `async_check_cancellation_recurrence` in [`repairs.py`](../../custom_components/roomba_plus/repairs.py).

### A dismissed notice rests for 30 days

This holds for furniture that moved. Cells of 15 cm that touch are one notice, with the lowest cell in its id: a sofa has
sixty of them.

Home Assistant knows that a notice was dismissed, not when, so the time is stored with the grid. A dismissal covers the cells
shown then. Cells added since bring the notice back.

To come back, it must be deleted first. Home Assistant keeps the dismissal when a notice is only raised again.

**Code:** `async_check_furniture_change`, `furniture_areas` in [`repairs.py`](../../custom_components/roomba_plus/repairs.py).

## Contacts and battery

**Applies to:** Classic.

Two notices, since they need different fields. Neither is about a battery that is merely old.

| Notice | Sign |
|---|---|
| battery contact | the level jumps by 25 points within 10 minutes, twice in a row; no battery does that |
| battery contact | each of three charges in a row ended lower than the one before |
| dock contact | more than 100 bounces, 10 unwanted undockings or 20 aborted charges in 30 days |

A charge counts only if it reached 99 % or lasted two hours. A robot sent out again after five minutes has not had
the time.

The dock's counters only ever rise, so their increase counts. Cleaned contacts start it anew.

`bbchg.smberr` counts errors between the robot and the chip in the battery. From 10,000 on it supports the other signs: one jump
is enough then, and half of the dock's limits.

All limits are estimates, set high on purpose.

**Tried before:** the dock's counters as they are. A robot once over the limit got the notice at every dock, for good.

**Seen on:** `smberr` 50,432 on an i7+ with a battery of seven years, 0 on an i8+ with one of three and a half.

**Code:** `async_check_battery_contact_issue`, `async_check_dock_health`, `_smberr_elevated` in [`repairs.py`](../../custom_components/roomba_plus/repairs.py), `DOCK_WINDOW_DAYS` in [`maintenance_store.py`](../../custom_components/roomba_plus/maintenance_store.py).

## The built-in Roomba integration

Home Assistant installs one copy of `roombapy` for all integrations.

| Home Assistant | What goes wrong | Notice |
|---|---|---|
| before 2026.11 | the built-in integration needs `roombapy` 1.x, Roomba+ needs 2.x: one of them does not start | both are set up, or the wrong library is there |
| from 2026.11 on | both use the same one and start; a robot takes one local connection at a time | the same robot is set up in both |

An ignored or disabled entry starts nothing and does not count. The library itself is checked as well: Home Assistant loads
the built-in integration also to look at a robot it found, without any entry.

**Code:** `async_check_core_roomba_conflict`, `core_roomba_shares_our_library` in [`repairs.py`](../../custom_components/roomba_plus/repairs.py).

---

[Development](README.md) · [Diagnostics](diagnostics.md) · [Maintenance](maintenance.md) · [Documentation home](../README.md)
