[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Migrations

# Migrations

What happens to an entry, its options and its entities when an older version of Roomba+ made them.

**Applies to:** all robots.

An entry has a version. When it is older than the one the code knows, Home Assistant calls `async_migrate_entry` before the setup, and
one step after the other lifts it by one. A step that has been published stays: somebody still has that version.

## Before you change something

All in [`migrations.py`](../../custom_components/roomba_plus/migrations.py):

| To change … | Where | Tests |
|---|---|---|
| add a step | at the end of `async_migrate_entry`, and `VERSION` in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py) | `TestNoVersionIsStranded` in [`test_migrations.py`](../../tests/test_migrations.py), and tests of its own with the real registry |
| rename entities | `_v18_rename_or_remove` is the pattern | `TestTakenTargetsAcrossSteps`, `TestPrefixSearchIgnoresStrangers` in [`test_migrations.py`](../../tests/test_migrations.py) |

## Every version finds a step

Each step asks for exactly one version. An entry that no step fits stays where it is, and Home Assistant does not load it, without a
reason in the log. So each step is a branch of its own and none is inside another.

Versions 3 to 9 jump to 10. The steps between them had the entity ids of one single installation in them and did nothing for any other.

**Code:** `async_migrate_entry` in [`migrations.py`](../../custom_components/roomba_plus/migrations.py).

| To version | What it changes |
|---|---|
| 2 | missions of the cloud are stored whole |
| 3 | two new fields in the maintenance store |
| 10 | from 3 to 9: nothing |
| 11 | the sensors for area and time are called after their 30 days, not "lifetime" |
| 12 | the floor, empty; English ids for these two sensors |
| 13 | English ids for pictures, buttons and a select |
| 14, 15 | English ids for three sensors; 15 finds those 14 could not |
| 16, 17, 18, 19 | English ids for everything left over, also under an older name of the device or without a unique id |
| 20 | nothing. Its first form renamed right ids to wrong ones |
| 21 | repairs what 20 and a start before it had renamed |
| 22 | the limit for much dirt, where none was set |
| 23 | the buttons of favorites get an id made of the favorite's number |
| 24 | five sensors most robots cannot fill are switched off |
| 25 | the device tracker is switched on |

## Entity ids do not depend on the language

Home Assistant makes the entity id of a new entity from its name, and so from the language, German in a German home. Cards and
automations look for the English one. Most steps from 11 to 21 rename such ids.

- **Found by the unique id**, which has no language. Only entities older than their unique id are found by the ending of their name.
- **Renamed, not made anew.** A renamed entity keeps its history and its statistics. A new one starts with an empty graph.
- **When the new id is taken**, the old entity goes, since the one in use has the right id already.
- **Only this entry's entities.** Other integrations have ids with the same endings.
- **None means "leave it"**, an empty text does not: Home Assistant refuses it as an id, and the whole migration ends there.

What is new needs no step: the entity id comes from the code now, see [The vacuum](vacuum.md).

**Code:** `_v18_rename_or_remove` in [`migrations.py`](../../custom_components/roomba_plus/migrations.py), `suggested_object_id` in [`entity.py`](../../custom_components/roomba_plus/entity.py).

## A default is only for new entities

`entity_registry_enabled_default` counts when an entity is registered for the first time. Whoever has it already keeps what they have. So a
changed default needs a step, and that step only touches what the integration has switched off (`disabled_by` is `INTEGRATION`). What the
user has switched off stays off.

**Code:** the steps to 24 and 25 in `async_migrate_entry` in [`migrations.py`](../../custom_components/roomba_plus/migrations.py).

---

[Development](README.md) · [Home Assistant](home-assistant.md) · [Upgrading](../UPGRADING.md) · [Documentation home](../README.md)
