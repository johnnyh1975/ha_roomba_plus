[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Home Assistant

# Home Assistant

What the code does because of Home Assistant: how an entry is set up, what a reload costs, and what must be gone when
an entry is.

**Applies to:** all robots, unless a rule says otherwise.

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| add something to the setup | [Setup](#setup) |
| add an option | [What is read at setup needs a reload](#what-is-read-at-setup-needs-a-reload) |
| start a task or a timer, or store a file | [When an entry goes](#when-an-entry-goes) |

What happens when iRobot rejects a login is in [The iRobot account](account.md).

## Times, units and unknown figures

| | Rule |
|---|---|
| A time that is stored | ISO text with its zone. A mission's are always in UTC, so they can be compared as text; `MissionRecord` converts what comes in, and reads a time without a zone as UTC. A maintenance time without one is local. |
| A day or an hour | in Home Assistant's zone (`dt_util.now()`, `dt_util.as_local()`), never in that of the process, which is UTC in many containers. |
| An area | square feet in the store and from the robot, m² in what is shown. `SQFT_TO_M2` in `const.py` is the only factor. |
| A duration | the unit is in the name: `_sec`, `_min`, `_hr`. |
| A figure nobody gave | `None`, never 0. A coordinate, a count or a level of 0 is a figure: ask `is None`, not `or`. |

**Code:** `in_utc` in [`mission_record.py`](../../custom_components/roomba_plus/mission_record.py), `stored_time` in
[`maintenance_store.py`](../../custom_components/roomba_plus/maintenance_store.py), `zone_middle` in
[`cloud_coordinator.py`](../../custom_components/roomba_plus/cloud_coordinator.py).

## Two setups

One entry is one robot. `async_setup_entry` parts early: a robot on the local network goes through the phases on the left,
one reached through the cloud through those on the right. What both have is done before they part, or in both.

```mermaid
flowchart TD
    S["async_setup_entry"] --> G{"local or cloud?"}
    G -->|local| C1["_phase_connect"] --> C2["_phase_spatial"] --> C3["_phase_data"] --> C4["_phase_cloud"] --> C5["_build_runtime_data"] --> C6["_phase_finalize"]
    G -->|cloud| P1["_prime_phase_connect"] --> P2["_prime_phase_cloud"] --> P3["_prime_phase_data"] --> P4["_build_prime_runtime_data"] --> P5["_prime_phase_finalize"]
```

Each phase fills its fields of a context, `_SetupContext` or `_PrimeSetupContext`, and reads those of the phases before it.

## Before you change something

All in [`__init__.py`](../../custom_components/roomba_plus/__init__.py), unless named otherwise:

| To change … | Function | Tests |
|---|---|---|
| the order at setup | `_phase_finalize`, `_prime_phase_finalize` | `TestPhaseFinalizeWiresTheRobotUp`, `TestTheTimeOfAMessageIsNotedFirst` in [`test_init.py`](../../tests/test_init.py), `TestAsyncSetupEntryPrime` in [`test_prime_setup.py`](../../tests/test_prime_setup.py) |
| how long a robot has to answer | `async_connect_or_timeout` | `TestConnectOrTimeout` in [`test_init.py`](../../tests/test_init.py) |
| which options reload the entry | `_async_reload_on_options_change`, `_seed_reload_baseline` | `TestReloadOnOptionsChangeIncludesCalendar`, `TestTheReloadBaselineIsSeeded` in [`test_init.py`](../../tests/test_init.py) |
| what an unload ends | `async_unload_entry` | `TestUnloadFlushesAndDisconnects`, `TestRealLifecycleWithTwoRobots` in [`test_init.py`](../../tests/test_init.py), `TestAsyncUnloadEntryCloudOnly` in [`test_prime_setup.py`](../../tests/test_prime_setup.py) |
| what a removed entry leaves | `async_remove_entry`, `_STORAGE_KEYS_TO_REMOVE` | `TestStorageKeyRegistry`, `TestAsyncRemoveEntry` in [`test_init.py`](../../tests/test_init.py) |

## Setup

### Both kinds of robot need it

What is added to one setup is missing in the other, and nothing fails: the option is there, is stored, and is read by nobody.
Ask of every step whether the other kind needs it too. `scripts/check_generation_parity.py` compares the calls it knows.

**Seen on:** Prime robots, one after the other without actions, presence scheduling, cleaning by dirt, the REST API and the listener for
changed options.

### Extras never stop the setup

Parts, schedules, favorites, the serial number, estimates and history are extras. When one cannot be read, the robot is set
up without it, and the log names the error. Only the connection to the robot decides whether the setup succeeds, and on a
local robot not even the [account](account.md#a-local-robot-runs-without-its-account).

**Tried before:** a message without the reason. A rate limit, a missing network and a wrong password read the same.

**Code:** `_phase_cloud`, `_prime_phase_cloud` in [`__init__.py`](../../custom_components/roomba_plus/__init__.py).

### What entities read comes before the entities

`async_forward_entry_setups` builds the entities. What they read or listen to is made before it: the runtime data, the
watcher for their availability, `MissionFlow`, the live position, the names of the rooms.

The callbacks of a local robot run in the order they were registered, and entities register theirs while they are built. So
these come first, in this order:

1. the time of the last message: an entity that ends a silence must see that it is over;
2. the abilities of the robot;
3. the mission: the map reads a message only when it is decided what it means for the mission.

A mission that was running before a restart is taken up again last, once Home Assistant has started. Before that, the
automations do not listen to its events.

**Code:** `_phase_finalize` in [`__init__.py`](../../custom_components/roomba_plus/__init__.py).

### Nothing slow in the event loop

Home Assistant reports a file that is read in its event loop. The client of a local robot reads the system's certificates when it is
made. They are read before in a thread, and roombapy keeps them.

What takes long and is not needed at once, runs as a task of the entry, which ends with it. Tasks may only be made in the
event loop. roombapy-prime receives in a thread of its own and hands over through async generators. A direct callback from
there must not call `async_create_task`.

**Code:** `_warm_tls_context` in [`__init__.py`](../../custom_components/roomba_plus/__init__.py).

### A robot gets 50 seconds

It has 40 seconds to say its name and 50 in all. One that has reported its mission by then but no name is set up as
"Roomba". One that has reported nothing counts as not connected, and Home Assistant tries again.

**Seen on:** a 980 with firmware 2.4.17, #295: its name comes 20 to 22 s after the connection starts. With 16 s it was never set up.

**Code:** `async_connect_or_timeout` in [`__init__.py`](../../custom_components/roomba_plus/__init__.py).

## Reload

### What is read at setup needs a reload

An option that decides whether an entity or a manager exists is read once. Saved without a reload, it does nothing until the next
restart. It belongs in `_RELOAD_TRIGGER_KEYS`, with its default. An option that is read each time it is used does not: a
reload in the middle of a mission costs the path. After saving one of those, the map and the maintenance sensors are told to
draw again.

The options in force are in the entry's `data`, the saved ones in `options`, and a difference reloads. An option that is missing in `data`
must count as its default. Otherwise the first saving of anything at all looks like a change. `_seed_reload_baseline`
copies the options that older entries have only in `options`.

**Seen on:** room sensors, the obstacle review and the maintenance list, switched on and not there. The path of a mission lost
because the room select had stored a room.

**Code:** `_async_reload_on_options_change`, `_seed_reload_baseline` in [`__init__.py`](../../custom_components/roomba_plus/__init__.py).

### An unload names the platforms that were loaded

A reload unloads with the new options already saved. So the list of platforms is kept at setup (`loaded_platforms`) and not worked
out again. Home Assistant refuses the whole unload when one of them was never loaded, and the entry is stuck until a restart.

**Code:** `_platforms_to_unload` in [`__init__.py`](../../custom_components/roomba_plus/__init__.py).

### An entity switched off is taken out of the registry

Without its platform an entity is not gone. It stays in the registry as "unavailable". So the calendars, the maintenance list
and the reminders are removed there, at setup and at unload.

**Code:** `_remove_switched_off_optional_entities` in [`__init__.py`](../../custom_components/roomba_plus/__init__.py).

## When an entry goes

### What setup starts, unload ends

Every timer, listener, waiting start and manager ends with the entry, by `async_on_unload` or in `async_unload_entry`. One that
goes on works beside its successor after a reload.

- A delayed write is done at once. Otherwise the old entry's state lands on the file the new one has already read.
- The repair notices of the entry are deleted. Home Assistant keeps them on its own, and the next setup makes
  those that still hold.
- A listener that removes itself must not be removed a second time by the unload. That raises `KeyError` and leaves the entry
  half unloaded.
- An error while tidying up is logged and never stops the unload.

**Seen on:** two presence managers after a reload, one of which overwrote the other's stored pause; a notice to name zones
that had long been named.

**Code:** `async_unload_entry`, `_async_clear_repair_issues`, `_reload_once_the_cloud_answers` in [`__init__.py`](../../custom_components/roomba_plus/__init__.py).

### A deleted entry leaves no file

Home Assistant calls `async_remove_entry` only when an entry is deleted, and does not know the integration's files. Every new
store needs its line in `_STORAGE_KEYS_TO_REMOVE`. Some of them hold the floor plan of a home.
`scripts/check_package_rules.py` reports a missing one.

**Code:** `async_remove_entry` in [`__init__.py`](../../custom_components/roomba_plus/__init__.py).

### An entity goes only when a list arrived without it

Home Assistant keeps every entity it has seen. Those made from a list of the cloud, such as favorites and parts, are removed when
the list no longer has them. An empty list removes nothing: it looks the same when the request has failed. Each kind is only
compared with its own list.

**Code:** `async_remove_stale_entities` in [`entity_cleanup.py`](../../custom_components/roomba_plus/entity_cleanup.py).

### What must outlive a restart is in a store

`RoombaData` holds what may start anew with Home Assistant. Not every field is for every robot: a Prime robot has no local
connection, a Classic one no `prime_` fields.

**Code:** `RoombaData` in [`models.py`](../../custom_components/roomba_plus/models.py).

### A blueprint is copied once

HACS installs the folder of the integration only, so the blueprints are in it and are copied into Home Assistant's own folder. A file that is
there already is left alone, since somebody may have changed it. One that was copied and then deleted does not come back. So a new version of a
blueprint replaces nothing: the release notes say so, and the user imports it again.

**Code:** [`blueprint_install.py`](../../custom_components/roomba_plus/blueprint_install.py).

### The robot's own device stays

With `async_remove_config_entry_device`, Home Assistant offers "Delete" on every device of the entry, also on one with
entities. The device of the robot is refused. Any other is left over from an older version or a replaced robot and may go.

**Code:** `async_remove_config_entry_device` in [`__init__.py`](../../custom_components/roomba_plus/__init__.py).

---

[Development](README.md) · [The iRobot account](account.md) · [Actions](actions.md) · [Documentation home](../README.md)
