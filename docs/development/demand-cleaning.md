[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Cleaning when it is dirty

# Cleaning when it is dirty

When Roomba+ starts a robot by itself because a mission found much dirt.

**Applies to:** Smart Map and Prime robots with an iRobot account.

## Before you change something

| To change … | Function | Tests |
|---|---|---|
| when it is dirty | `should_trigger`, `async_evaluate_prime` in [`dirt_threshold_manager.py`](../../custom_components/roomba_plus/dirt_threshold_manager.py) | [`test_dirt_threshold_manager.py`](../../tests/test_dirt_threshold_manager.py) |
| what keeps it from starting | `gate_blocked` in [`dirt_threshold_manager.py`](../../custom_components/roomba_plus/dirt_threshold_manager.py) | [`test_dirt_threshold_manager.py`](../../tests/test_dirt_threshold_manager.py) |

## Two ways to tell

| | Classic | Prime |
|---|---|---|
| Dirty is | more dirt per m² in the last mission than usual, by half more unless set otherwise | a score per room, and iRobot's limit for it |
| Usual is | the median of this weekday from four missions on, else of the last 20 | |
| It starts | a whole clean, since the dirt of a mission has no room | the one dirtiest room |

A Prime score belongs to a map. The map is the one the robot is on, or was last on. Unlike an action called by a person, a start of its own
does not use the map chosen in Home Assistant: without a place it does nothing.

**Code:** `should_trigger`, `async_evaluate_prime`, `async_read_prime_clean_scores` in [`dirt_threshold_manager.py`](../../custom_components/roomba_plus/dirt_threshold_manager.py).

## Nobody asked for this start

So whatever speaks against it counts, for both kinds of robot:

- somebody is at home, where presence is used
- a blocking sensor is on, also when the option is to cancel and not to wait
- the robot is in a mission or, on Prime, not on its dock. This is asked again after the cloud has answered
- the last start of this kind is less than six hours ago, also one that failed. Otherwise the end of one room would start the next

**Code:** `gate_blocked` in [`dirt_threshold_manager.py`](../../custom_components/roomba_plus/dirt_threshold_manager.py).

---

[Development](README.md) · [Starts that wait](waiting-starts.md) · [Schedules](schedules.md) · [Documentation home](../README.md)
