[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Dialogs

# Dialogs

How a robot gets into Home Assistant, and what the dialogs under "Configure" may ask.

**Applies to:** all robots, unless a rule says otherwise. How a dialog has to look and read is in the
[UX standard](../../CONTRIBUTING.md#ux-standard), what the user does in [Getting started](../getting-started.md).

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| know which way a robot takes | [Adding a robot](#adding-a-robot) |
| know what a new password changes | [One new password for all robots](#one-new-password-for-all-robots) |
| add an option | [Options](#options) |
| know which rooms are asked for | [Naming rooms](#naming-rooms) |

When a login is made, and what a rejected one does, is in [The iRobot account](account.md).

## Before you change something

All in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py), with their tests in [`test_config_flow.py`](../../tests/test_config_flow.py):

| To change … | Function | Tests |
|---|---|---|
| which way a robot takes | `_goes_to_prime`, `_is_classic_sku`, `async_step_user` | `TestAnUnknownSkuTakesThePrimePath`, `TestLocalDiscoveryFiltersOnPositiveClassicMatch` |
| what follows a login | `async_step_prime_robot_picker`, `_async_continue_with_account` | `TestAsyncStepPrimeRobotPicker`, `TestAsyncStepPrimeClassicIp` |
| address or password of an entry | `async_step_reconfigure`, `async_step_reauth_confirm` | `TestReconfigureStep`, `TestReauthConfirmForm` |
| an option | `async_step_settings`, `SETTINGS_SECTIONS` | `TestAsyncStepSettingsBranchesByConnectionType`, `TestOptionsMenu`, `TestEveryMenuEntryIsReachable` |
| naming rooms | `async_step_zones`, `async_step_smart_zones` | `TestAsyncStepZonesEphemeral`, `TestSmartZonesNamingStep` |

## Adding a robot

```mermaid
flowchart TD
    A["Add integration"] --> Q{"account or network?"}
    F["found on the network"] --> S{"known as Classic?"}
    S -->|no| L["log in to the account"]
    S -->|yes| P
    Q -->|account| L
    Q -->|network| P{"password known from an account?"}
    L --> R["choose the robot"]
    R -->|Prime| E["entry"]
    R -->|Classic| I["its address, found or typed"] --> E
    P -->|yes| V["try it on the robot"] --> E
    P -->|no| H["HOME button, or typed"] --> E
```

### An unknown robot goes through the account

A Prime robot answers the search on the network like a Classic one, but cannot be connected there. Its part number tells them
apart. No new Classic models appear, while Prime gets new ones. So a number in neither table counts as Prime: `_goes_to_prime` asks
"not known as Classic", never "known as Prime".

Such a robot is missing in the list of local robots. The log says that the account works for it. A report is asked for only after
the [setup](home-assistant.md), when there is a diagnostics download to send.

**Tried before:** "not known as Prime". The dialog offered robots that then failed at the HOME button.

**Code:** `_goes_to_prime`, `_is_classic_sku`, `_log_unknown_skus` in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py).

### The account comes first

It works for every robot, finds all of them at once and needs no button. For a Classic robot it brings the local password, and only the
address is missing. That is looked for on the network by the robot's id, and asked for when it is not found. The network
stays for those who want no account. Its search takes about half a minute, so it starts only when it is chosen, and shows that
it runs.

An account another entry already uses is offered, so nobody types it again. It still logs in: only a new login
lists a robot added since.

**Seen on:** a user with two i7 read that the account was "for newer models", and extracted his password with a script.

**Code:** `async_step_user`, `async_step_search`, `async_step_known_account`, `async_step_prime_classic_ip` in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py).

### A robot that is found costs no login

Home Assistant opens the first form of a found robot by itself, after every restart. So up to there, only logins that entries already
hold are read. Nothing goes to the cloud or to the robot. A password from there is tried on the robot when the user answers.
If the robot rejects it, the HOME button follows, with the reason.

**Code:** `_async_link_via_known_account`, `_async_verify_account_password` in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py).

### One dialog adds one robot

That is Home Assistant's rule. The account's other robots are announced and appear under "Discovered", one click each. The
announcement holds the robot's id and the account's address, no password. The password is read from an entry when the user clicks. A
dialog opened from such a card adds this robot only, even when it has to ask for the account again.

**Code:** `_announce_other_robots`, `async_step_integration_discovery_confirm`, `_async_continue_with_account` in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py).

### An empty account says why

| The answer | When |
|---|---|
| the robots belong to another account | the login names robots of another owner, as after buying a used one |
| the robots are missing in the login | the app's list of devices has robots, the login none. **Assumed**, not seen yet |
| no robots | neither of the two |

**Tried before:** "all robots are set up already", also to a user who had none (#218).

**Code:** `_async_why_no_robots` in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py).

### A robot can be held by the built-in integration

**Applies to:** Classic.

A robot takes one local connection. If the built-in Roomba integration has an active entry for it, the dialog says so and not
"cannot connect". From Home Assistant 2026.11 both can be loaded side by side.

An attempt that is given up must close its connection. Otherwise the next one finds the robot taken.

**Code:** `_connect_error`, `validate_input` in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py).

## Changing an entry

### One new password for all robots

A changed iRobot password makes every robot of the account fail at once. The user is asked once. The new password goes to every entry
that had the same address and the same old password, and they reload.

It does not go to an entry with another password, which may be the right one, nor to any entry when the address changes: then
only this robot has moved. Switching the cloud off is a choice for one robot too.

**Code:** `_async_update_account_siblings` in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py).

### A working local connection makes the entry local

When a robot set up over the cloud answers on the network with "Reconfigure", its entry becomes a local one and the entities only
Prime has go. A Prime robot never gets that far.

**Seen on:** a Combo j9+ whose part number was unknown when it was added.

**Code:** `async_step_reconfigure` in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py).

## Options

### A dialog shows what works on this robot

An option without effect is not shown: not the robot's position for one that sends it by itself, nor the pictures of obstacles for
one without a camera. One that is on stays visible, so that it can be switched off. A menu entry whose step refuses this robot, or
a step no menu leads to, is a fault.

Both kinds of robot have their own form in `async_step_settings`. An option both need goes into both, and its key into one of
`SETTINGS_SECTIONS`. Whether it reloads the entry is
[another question](home-assistant.md#what-is-read-at-setup-needs-a-reload).

**Seen on:** presence scheduling and cleaning by dirt, which worked on Prime and could not be switched on.

**Code:** `async_step_init`, `_show_settings` in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py).

### Two options are off for a reason

| Option | Off, because |
|---|---|
| room names in the picture | the xiaomi-vacuum-map-card writes its own names over the map, and both would stand on each other. Other cards need them |
| zones on a Prime map | they fill the picture. Three boxes, since they answer three questions: where to clean, where not to go, where not to mop |

The maintenance list is on for new robots: it is empty while nothing is due. A robot from before keeps what it has.

**Code:** `_NEW_INSTALL_OPTIONS` in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py).

### The entry can go while a dialog is open

Saved options reload the entry, and for some seconds it has no runtime data. Every step gets it from `_loaded_data`, which
closes the dialog and says so.

**Code:** `_loaded_data` in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py).

## Naming rooms

### Only what the map on the screen answers

A form that asks for names shows the map, and each field carries the number that stands in the picture. Without a picture there is no
form, but a sentence that says why. A field left empty is a room without a name, so nothing is filled in: an unchanged
"Zone 21" would be stored as a name.

A Smart Map robot is asked only for rooms on the map that have no name anywhere. Without an account Roomba+ knows its rooms by
number only. For those who know the numbers there is a form of its own, "Manually enter Smart Map zones".

A name equal to the cloud's is not stored as the user's own, so that a later change in the app comes through.

**Tried before:** a field for every number ever seen. A user had twelve fields to fill, most for rooms the account had named, and
numbers that no app shows.

**Code:** `async_step_zones`, `async_step_smart_zones`, `_save_zone_edits_atomic` in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py).

### Names from roomba_rest980 are read from its entities

**Applies to:** Classic robots with a Smart Map.

The import reads the `room_data` of that integration's selects. It takes rooms only, since a zone can have a room's number, and
only those of the robot's map. A name the user has given here stays.

The selects are made when Home Assistant starts, and only while the rest980 server answers. So Roomba+ is installed and Home Assistant
restarted first, and the server stopped after that. Otherwise there is nothing to read, which looks like an account
without rooms.

**Code:** `_discover_rest980_rooms`, `_rest980_is_zone` in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py).

---

[Development](README.md) · [The iRobot account](account.md) · [Home Assistant](home-assistant.md) · [Documentation home](../README.md)
