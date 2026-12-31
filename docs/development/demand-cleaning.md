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

### A higher score is dirtier

The score of a room rises while it is not cleaned and is 0 after a clean. The limit comes in the same answer (`clean_score_ranges`), so nothing
is estimated here. Without one, 0.7 counts, the highest seen: a late clean costs less than a robot in a room where somebody sits.

An answer that cannot be read is treated like one without dirty rooms. Both mean that nothing is started.

**Seen on:** an account with eleven rooms: 0.0 after the newest mission, 0.6973 in a room not cleaned for twenty missions, with a limit of 0.7.

**Code:** `dirty_rooms` in [`prime_dirt.py`](../../custom_components/roomba_plus/prime_dirt.py).

## Nobody asked for this start

So whatever speaks against it counts, for both kinds of robot:

- somebody is at home, where presence is used
- a blocking sensor is on, also when the option is to cancel and not to wait
- the robot is in a mission or, on Prime, not on its dock. This is asked again after the cloud has answered
- the last start of this kind is less than six hours ago, also one that failed. Otherwise the end of one room would start the next

**Code:** `gate_blocked` in [`dirt_threshold_manager.py`](../../custom_components/roomba_plus/dirt_threshold_manager.py).

### A sensor that cannot be read does not block

A blocking sensor that is unavailable, unknown or renamed lets the start through: an empty battery in a door contact would keep the robot in
for good. The log names it before each start.

**Code:** `unreadable_entities`, `warn_of_unreadable` in [`blocking_manager.py`](../../custom_components/roomba_plus/blocking_manager.py).

---

[Development](README.md) · [Starts that wait](waiting-starts.md) · [Schedules](schedules.md) · [Documentation home](../README.md)
