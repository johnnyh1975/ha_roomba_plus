[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › The tracker

# The tracker

What the device tracker shows as the robot's place, and how a room becomes an area of Home Assistant.

**Applies to:** all robots, unless a rule says otherwise.

| You want to … | |
|---|---|
| change something: which function, which tests | [Before you change something](#before-you-change-something) |
| know why it does not show a room | [A place, or why there is none](#a-place-or-why-there-is-none) |
| know which area a room gets | [From a room to an area](#from-a-room-to-an-area) |

## Before you change something

| To change … | Function | Tests |
|---|---|---|
| what it shows | `RoombaDeviceTracker` in [`device_tracker.py`](../../custom_components/roomba_plus/device_tracker.py) | [`test_device_tracker.py`](../../tests/test_device_tracker.py) |
| the area of a room | `async_area_for_room` in [`area_resolver.py`](../../custom_components/roomba_plus/area_resolver.py) | [`test_area_resolver.py`](../../tests/test_area_resolver.py) |

## A place, or why there is none

The state is a name, not a point on the globe. It is written straight to `state`: Home Assistant ends `location_name` in 2027.7.
An automation should use the attributes `room` and `area_id`, since the state is translated here.

The first that applies is shown:

| The robot … | State |
|---|---|
| reports an error | error, also in the phase `stop`: a robot that failed to dock ends its mission like that |
| stands where it was stopped, `stop` | the room while the mission is open, else stopped |
| is on the dock and at rest | docked |
| is on the dock, which empties, washes or dries | dock busy |
| is stuck | stuck. The mission is not over, so this is no end phase |
| cleans | the room, else cleaning |

On a Prime robot the phase comes from another coordinator than the names of the rooms. The tracker listens to both.

**Tried before:** each of the first five was shown as docked or cleaning. One robot was "cleaning" for nine days after its battery had
run flat.

**Code:** `RoombaDeviceTracker` in [`device_tracker.py`](../../custom_components/roomba_plus/device_tracker.py).

### Names come after the entity

**Applies to:** Prime.

The room is the one of the last event in the [timeline](rooms.md#the-timeline-says-where-the-robot-is). Its names are read from the cloud and
kept. Rooms come first, zones only once a map was drawn. So they are read again as long as there is an id that was not looked at yet,
also one that was then left out for a good reason. Counting the names would ask again with every message.

With several maps, the map the robot is on decides which name an id has.

**Code:** `_async_refresh_prime_rooms`, `_resolve_prime_room` in [`device_tracker.py`](../../custom_components/roomba_plus/device_tracker.py).

## From a room to an area

An area is a room of the home in Home Assistant. A zone would be a circle on the globe, and does not fit.

1. The user's own mapping, made for `vacuum.clean_area`. It is kept in the options of the vacuum's registry entry, by area, each with a
   list of rooms.
2. A mapped room with this name, whatever form its id has.
3. An area with this name.

A Prime room known by its id alone gets an area only if all maps agree on it, or the map is known.

The tracker, the events and the area sensors all ask here. Home Assistant has no standard for the current area on a vacuum, so none is
invented.

**Code:** `async_area_for_room`, `_mapping_from_options`, `_area_for_prime_region` in [`area_resolver.py`](../../custom_components/roomba_plus/area_resolver.py).

---

[Development](README.md) · [Rooms](rooms.md) · [The vacuum](vacuum.md) · [Documentation home](../README.md)
