[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › The REST API

# The REST API

Why the endpoints answer as they do. What they answer is in the [REST API reference](../API.md).

**Applies to:** all robots, unless a rule says otherwise.

## Before you change something

The Roomba+ Card reads these endpoints and is updated on its own. It can be newer or older than the integration.

| To change … | Function | Tests |
|---|---|---|
| the shape of an answer | the view in [`api_views.py`](../../custom_components/roomba_plus/api_views.py), and [API.md](../API.md) | [`test_api_views.py`](../../tests/test_api_views.py) |
| the version | `ROOMBA_PLUS_API_VERSION` in [`api_views.py`](../../custom_components/roomba_plus/api_views.py), with a line in [API.md](../API.md#api-version) | [`test_api_views.py`](../../tests/test_api_views.py) |

The version goes up when a reader can trip over the change: something is gone, renamed, has another type, unit or meaning, or can be
null now. It stays when something is added. It is sent as a header, since two endpoints answer with a bare list.

## The list of missions has two sources

With an account, the rows come from the cloud, since it knows most about a mission. Then the stored missions are added that the
cloud never had. A stored mission the cloud knows carries one of the fields only the cloud fills.

**Tried before:** the cloud alone. The summary, which is made from the stored missions, counted three for a day and the list
had two.

**Code:** `MissionHistoryView`, `_local_record_has_cloud_merge_signal` in [`api_views.py`](../../custom_components/roomba_plus/api_views.py).

### Two records of one mission are found by their start

The cloud's rows have no rooms, so the names come from the stored mission that started within two minutes. The row has no id
to go by.

**Tried before:** the end. A mission that recharges ends an hour later for one side than for the other.

**Code:** `_inject_zones`, `_build_local_zones_index`, `_nearest` in [`api_views.py`](../../custom_components/roomba_plus/api_views.py).

## Hazards are in the robot's coordinates

Places where the robot got stuck are in millimetres from the dock. Obstacles and no-go zones are in the iRobot map's
coordinates, and are converted once the two have been [aligned](positions.md). Until then they keep the map's, say so in `space`, and
have no direction and distance: those would be from the map's origin and not from the dock.

**Code:** `MissionHistoryView` in [`api_views.py`](../../custom_components/roomba_plus/api_views.py).

## What is imported is checked first

The type of each field is checked at the door. A wrong one would be stored, and every later reader would fail on it, also after a
restart. At most twice as many missions as the store holds are taken in one go.

**Code:** `MissionHistoryImportView` in [`api_views.py`](../../custom_components/roomba_plus/api_views.py).

## A day's share of a lifetime count

Running hours and battery cycles are noted at the end of each mission and change only with a mission. So the share of a day is its last
value less the last one before that day, however long ago that was. Without one before it, the share is unknown, not 0.

**Code:** `DailyDigestView` in [`api_views.py`](../../custom_components/roomba_plus/api_views.py).

---

[Development](README.md) · [Missions](missions.md) · [REST API reference](../API.md) · [Documentation home](../README.md)
