[Roomba+](../README.md) › [Documentation](README.md) › Roomba+ REST API

# Roomba+ REST API

Internal mission history, household aggregates, and obstacle data exposed as HA REST endpoints.

**Both generations.** These endpoints read the integration's own mission store,
which is filled from the local connection on Classic robots and from iRobot's
cloud on Prime ones. The response shape is the same either way; a field a
particular robot never reports is absent rather than zero.

On a Prime robot `format=hazards` is always empty (stuck pins come from the
local grid, which Prime has no source for), and the mission map endpoint
answers 404. Each section says which robots it applies to.

---

## Authentication

All endpoints except the care guides (signed links, see [GET /care](#get-careentry_idguide)) require a Home Assistant long-lived access token passed as a Bearer header:

```bash
curl -H "Authorization: Bearer <long-lived-token>" \
     https://<ha-host>/api/roomba_plus/<entry_id>/mission_history
```

Unauthorized requests receive a `401` from the HA framework (`{"message": "Unauthorized"}`).

**Finding your `entry_id`:** Settings → Devices → Roomba+ → ⋮ → System information, or via Developer Tools:

```
{{ config_entries.async_entries('roomba_plus')[0].entry_id }}
```

---

## API version

Every response carries an `X-Roomba-Plus-Api-Version` header with a
single integer. The Lovelace card and the integration update on their
own schedules, so a reader checks the number before relying on a
behaviour. A missing header means a release before 4.2.11; treat it
as `0`.

**The number rises only for a change an existing reader can trip over:**
- an endpoint, field or documented value removed or renamed;
- a field's type, unit or meaning changed;
- a field documented as never null becoming nullable;
- a different status code for a case that already had one.

**It does not rise for additions** that a reader ignoring unknown fields
survives: new endpoints, new fields, new query parameters with a
default, new `format` values, new values of a field documented as open
(`source`, `result`). Readers must ignore unknown fields and tolerate
unknown values of those fields.

Compare with `>=`: version `n` includes everything below it. Stable and
beta releases with the same API carry the same number.

| Version | Since | Change |
|---|---|---|
| 1 | 4.2.11 | The header itself |
| 2 | 4.2.19 | `format=hazards`: pins from the map (`robot_learned`, `keepout`) are in pose space once the map is aligned, and say so in the new `space` field; before alignment their `bearing_deg` and `distance_mm` are `null` |

Also in 4.2.19, as additions: the endpoints exist on Prime-only households,
Prime records list their rooms in `zones`, and `/household` reports
Prime maintenance in `maintenance_due`.

---

## Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/roomba_plus/{entry_id}/mission_history` | Mission history (summary / records / hazards / export / zone_coverage_health) |
| `POST` | `/api/roomba_plus/{entry_id}/mission_history/import` | Import a history export bundle |
| `GET` | `/api/roomba_plus/{entry_id}/digest` | One-day summary for a single robot |
| `GET` | `/api/roomba_plus/{entry_id}/maintenance` | Maintenance entries of a single robot |
| `GET` | `/api/roomba_plus/{entry_id}/schedules` | Cleaning schedules of a single robot, and what its format can store |
| `GET` | `/api/roomba_plus/care/{entry_id}/{guide}` | A care guide page, signed link, no token |
| `GET` | `/api/roomba_plus/household` | Household aggregate across all robots |
| `GET` | `/api/roomba_plus/{entry_id}/mission/{mission_id}/explain` | Anomaly explanation for a specific mission |
| `GET` | `/api/roomba_plus/{entry_id}/mission/{n_mssn}/path` | Room-granular path reconstruction for a mission |
| `GET` | `/api/roomba_plus/{entry_id}/missions/{record_id}/map.json` | Coordinate-level coverage for one finished mission |
| `GET` | `/api/roomba_plus/{entry_id}/missions/{record_id}/map.png` | Rendered coverage image for one finished mission |
| `GET` | `/api/roomba_plus/{entry_id}/naming_map.png` | The map the room-naming form shows. Internal: reached through a signed link from the form, not part of the stable API |

### HTTP status codes

| Code | Condition |
|---|---|
| `200` | Normal response — may be empty array |
| `400` | Unknown `format` value |
| `404` | `entry_id` not found |
| `503` | Integration still initialising or cloud coordinator unavailable |

---

## GET /mission_history

```
GET /api/roomba_plus/{entry_id}/mission_history
```

| Parameter | Type | Default | Values | Notes |
|---|---|---|---|---|
| `format` | string | `summary` | `summary` / `records` / `hazards` / `export` / `zone_coverage_health` | Response shape |
| `days` | int | 28 (summary) / 90 (records) | 1–90 | Ignored for `hazards`, `export` and `zone_coverage_health` |

---

### format=summary

**Applies to:** all robots

Day-aggregated view. Always available — uses local MissionStore, no cloud required.

**Ordering:** ascending by date (oldest first).

```json
[
  {
    "date": "2026-06-01",
    "total": 3,
    "completed": 2,
    "stuck": 1,
    "area_sqft": 640.5,
    "result": "stuck",
    "dirt_density": 0.42,
    "relative_to_baseline": 1.23,
    "room_dirt_index": {
      "19": 1.4,
      "21": 0.8
    }
  }
]
```

| Field | Type | Null? | Notes |
|---|---|---|---|
| `date` | string (YYYY-MM-DD) | Never | Local calendar date (HA timezone) |
| `total` | int | Never | All missions in this day |
| `completed` | int | Never | Missions with result `completed` or `stuck_and_resumed` |
| `stuck` | int | Never | Missions with result `stuck` or `stuck_and_abandoned` |
| `area_sqft` | float | Yes | Null for 600-series or days with no area data |
| `result` | string | Never | Dominant result: `error` > `stuck` > `completed` > `cancelled` > `none` |
| `dirt_density` | float | Yes | Median dirt events/m² for the day. Null without cloud credentials or < 5 records. |
| `relative_to_baseline` | float | Yes | `dirt_density / p30d_median`. 1.0 = average day. |
| `room_dirt_index` | object | Yes | Dirt of each room of the active map, relative to the average room of that map (1.0 = average). Keys are region IDs. Null until 2 rooms of the map have figures. |

```bash
curl -H "Authorization: Bearer <token>" \
     "https://<ha>/api/roomba_plus/<entry_id>/mission_history?format=summary&days=14"
```

---

### format=records

**Applies to:** all robots; the cloud's records with the iRobot account

Per-mission unified records. Source is cloud when credentials are configured and coordinator is healthy; falls back to local MissionStore.

**Ordering:** ascending by `started_at` (oldest first).

```json
[
  {
    "id": "m_1734567890",
    "started_at": "2026-06-01T14:22:00+00:00",
    "ended_at": "2026-06-01T15:04:00+00:00",
    "duration_min": 42,
    "run_min": 38,
    "area_sqft": 312.0,
    "result": "completed",
    "initiator": "schedule",
    "zones": ["Kitchen", "Hallway"],
    "error_code": null,
    "rooms_to_retry": [],
    "skipped_rooms": [],
    "missed_rooms": [],
    "recharges": 0,
    "evacuations": 1,
    "dirt_events": 14,
    "wifi_signal": [0, 35, 65, 0, 0],
    "room_coverage": {"kitchen": 0.87, "hallway": 0.64},
    "alignment_confidence": 0.82,
    "source": "cloud"
  }
]
```

| Field | Type | Cloud source | Local source |
|---|---|---|---|
| `id` | string | `"c_{startTime}"` | `"m_{started_at_ts}"` |
| `started_at` | string (ISO UTC) | From `startTime` (unix) | From `started_at` |
| `duration_min` | int / null | `durationM` or `doneM` | `duration_min` |
| `run_min` | int / null | `runM` | Always null |
| `area_sqft` | float / null | `sqft` | `area_sqft` |
| `result` | string | From `done`, `done_raw` and `pauseId` | `result` |
| `initiator` | string | `initiator` | `initiator` |
| `zones` | array | Injected from local MissionStore | `zones` |
| `error_code` | int / null | Computed from `pauseId` | `error_code` |
| `ended_by` | string / null | Always null | `low_battery` when a Classic robot drove home to recharge and ended the mission there instead of cleaning on (result `cancelled`); else null (4.9) |
| `rooms_to_retry`, `skipped_rooms`, `missed_rooms` | array / null | From the mission stored in Roomba+, matched by its start | As for the cloud source |
| `recharges` | int / null | `chrgs` | null (populated from merge if credentials configured) |
| `evacuations` | int / null | `evacs` | null (populated from merge if credentials configured) |
| `dirt_events` | int / null | `dirt` | null (populated from merge if credentials configured) |
| `wifi_signal` | array / null | `wlBars` — 5-element histogram, share of the mission at 4, 3, 2, 1 and 0 bars (index 0 = strongest) | null (populated from merge if credentials configured) |
| `room_coverage` | object / null | Per-room fraction from timeline | null |
| `alignment_confidence` | float / null | UmfAligner confidence 0.0–1.0 | null |
| `source` | string | `"cloud"` | `"local"` |

**`rooms_to_retry`** (4.9.1): the rooms the mission skipped or did not reach, by name, as `roomba_plus.retry_missed_rooms` would clean them; `skipped_rooms` and `missed_rooms` say which of the two each room is. `[]` when it is known that no room is missing; `null` when it is not: a whole-home mission without a skip, rooms the cloud has not reported yet, a mission ended early in its last room, or no matching mission in Roomba+. Then all three are `null`.

**`result` values:** `completed` · `cancelled` · `error` · `stuck` · `stuck_and_resumed` · `stuck_and_abandoned` · `blocked_timeout` · `cancelled_by_user` · `unknown`

A Prime robot's bin emptied from the app is no mission here: the history lists it as a mission of its own, and Roomba+ keeps it out of the mission store (`evac_only`).

```bash
curl -H "Authorization: Bearer <token>" \
     "https://<ha>/api/roomba_plus/<entry_id>/mission_history?format=records&days=30"
```

---

### format=hazards

**Applies to:** Classic robots that report their position (empty on Prime)

Obstacle pin array from GridStore stuck hotspots and UMF-detected obstacle centroids.

**One frame.** Place pins only where `space` is `pose`.

**Gate:** requires map capability ≠ NONE. Returns `[]` for 600-series robots.

```json
[
  {
    "gx": 12,
    "gy": 8,
    "x_mm": 1800.0,
    "y_mm": 1200.0,
    "stuck_count": 5,
    "room_name": "Kitchen",
    "bearing_deg": 47,
    "distance_mm": 2160,
    "source": "stuck_events",
    "space": "pose",
    "dominant_weekday": 0,
    "dominant_hour": 9
  }
]
```

| Field | Type | Null? | Notes |
|---|---|---|---|
| `gx`, `gy` | int | Yes — null for `robot_learned` | GridStore grid cell coordinates |
| `x_mm`, `y_mm` | float | Never | Dock-relative mm (pose space) when `space` is `pose`. When `space` is `umf`, the map's own units — see below |
| `space` | string | Never | `pose` or `umf`. Stuck pins are always `pose`. Pins from the map (`robot_learned`, `keepout`) are converted to `pose` once the map is aligned with the robot's own coordinates; before that they stay in the map's units and say `umf` |
| `x_umf`, `y_umf` | float | Absent on stuck pins | The map's own coordinates of a `robot_learned` or `keepout` pin, whatever `space` says |
| `stuck_count` | int | Yes — null for `robot_learned` | Accumulated stuck events in this cell |
| `room_name` | string | Yes — null without UMF alignment | Room from UmfAligner (confidence ≥ 0.70) |
| `bearing_deg` | int | Yes — null when `space` is `umf` | Compass bearing from dock |
| `distance_mm` | int | Yes — null when `space` is `umf` | Euclidean distance from dock |
| `source` | string | Never | `stuck_events` / `robot_learned` / `keepout` |
| `dominant_weekday` | int | Yes | 0=Monday..6=Sunday. Only set for `stuck_events` pins with ≥8 stuck events and a ≥60% dominant time slot — pins with fewer (down to the 3-event display threshold) always show `null` here, that's expected |
| `dominant_hour` | int | Yes | 0-23, paired with `dominant_weekday` — always both-null or both-set |

```bash
curl -H "Authorization: Bearer <token>" \
     "https://<ha>/api/roomba_plus/<entry_id>/mission_history?format=hazards"
```

---

### format=export

**Applies to:** all robots

Full mission log as a versioned JSON bundle for backup and migration.
The records are as stored: besides the fields of `format=records`, they
may carry internal ones, such as `end_unknown` on a Classic mission that
ended while Home Assistant was away, until the cloud's end replaces its
own.

```json
{
  "export_version": 1,
  "exported_at": "2026-06-01T14:22:00Z",
  "blid": "abc123",
  "record_count": 810,
  "records": [...]
}
```

```bash
curl -H "Authorization: Bearer <token>" \
     "https://<ha>/api/roomba_plus/<entry_id>/mission_history?format=export" \
     -o roomba_backup.json
```

---

### format=zone_coverage_health

**Applies to:** Smart Map robots with the iRobot account · Prime (empty on a 600-series)

Per-room cleaning-cadence health, self-calibrated against each room's own historical rhythm — not a fixed schedule. A room is `overdue` only relative to its own typical interval between cleans, learned from `last_cleaned_rooms` timestamps over the last 90 days.

**Gate:** requires cloud enrichment (`last_cleaned_rooms` data) — returns `{}` for 600-series robots or before enough room-tagged mission history exists.

```json
{
  "Kitchen": {
    "days_since_last": 21.0,
    "expected_interval_days": 7.0,
    "status": "overdue"
  },
  "Bedroom": {
    "days_since_last": 3.0,
    "expected_interval_days": null,
    "status": "insufficient_data"
  }
}
```

| Field | Type | Null? | Notes |
|---|---|---|---|
| `days_since_last` | float | Never | Days since this room's last recorded clean |
| `expected_interval_days` | float | Yes — while under 3 recorded intervals | This robot's own mean interval between cleans of this room |
| `status` | string | Never | `healthy` / `overdue` / `insufficient_data` |

```bash
curl -H "Authorization: Bearer <token>" \
     "https://<ha>/api/roomba_plus/<entry_id>/mission_history?format=zone_coverage_health"
```

---

## POST /mission_history/import

**Applies to:** all robots

Import a bundle produced by `format=export`. Records are deduplicated by `id` — existing records are never overwritten. Safe to run multiple times.

```
POST /api/roomba_plus/{entry_id}/mission_history/import
Content-Type: application/json
```

Body: the JSON produced by `format=export`.

```json
{
  "imported": 42,
  "skipped": 768,
  "errors": []
}
```

```bash
curl -X POST \
     -H "Authorization: Bearer <token>" \
     -H "Content-Type: application/json" \
     -d @roomba_backup.json \
     "https://<ha>/api/roomba_plus/<entry_id>/mission_history/import"
```

---

## GET /digest

**Applies to:** all robots

Compact one-day summary for a single robot — built for a card's "Today" status slot.

```
GET /api/roomba_plus/{entry_id}/digest?date=2026-06-16
```

| Parameter | Type | Default | Notes |
|---|---|---|---|
| `date` | string (`YYYY-MM-DD`) | today | Robot's local timezone |

```json
{
  "missions": 2,
  "area_m2": 72.1,
  "stuck_events": 0,
  "demand_cleans": 1,
  "filter_hours_today": 1.4,
  "battery_cycles_today": 2
}
```

`filter_hours_today` and `battery_cycles_today` are the genuine increase in
the robot's lifetime hour/charge-cycle counters attributable to that
specific day — not an estimate. Both are `null` (never a guessed `0`) when
there's no earlier mission to compare against, e.g. the very first day this
robot has any recorded history.

```bash
curl -H "Authorization: Bearer <token>" \
     "https://<ha>/api/roomba_plus/<entry_id>/digest?date=2026-06-16"
```

---

## GET /maintenance

**Applies to:** all robots

The robot's maintenance entries, as `sensor.{name}_maintenance` lists them
in `items`. Both generations. Read-only: an entry is marked done
with the `roomba_plus.maintenance_done` action.

```
GET /api/roomba_plus/{entry_id}/maintenance
```

```json
{
  "level": "soon",
  "generated_at": "2026-10-17T15:00:00+02:00",
  "items": [
    {"id": "replace.filter", "action": "replace", "part": "filter",
     "level": "soon", "used": 0.84, "remaining": 8.0, "unit": "hours",
     "due": "2026-10-24T15:00:00+02:00", "interval": 52.0,
     "interval_unit": "hours", "interval_source": "profile",
     "last_done": "2026-09-01T10:00:00+02:00", "wear_rate": 1.1,
     "part_id": null, "guide_url": null, "buy_url": null,
     "hint": "replace.filter", "done": "local", "snoozed_until": null,
     "error": null, "reason": null, "guide_id": "replace_filter"}
  ]
}
```

`404` for an unknown entry, `503` while the robot is starting.

---

## GET /schedules

**Applies to:** all robots

The robot's cleaning schedules, what its format can store, the schedule
hold and, on Prime, the quiet hours. Read from what Roomba+ already holds
(the robot's state on Classic, the last schedule read on Prime, every 15
minutes and after every change), never from the cloud on request. Written
with the `create_schedule`, `update_schedule` and `delete_schedule`
actions; [Schedules](guides/schedules.md) explains them.

```
GET /api/roomba_plus/{entry_id}/schedules
```

```json
{
  "format": "prime",
  "can_create": true,
  "cannot_create_reason": null,
  "limits": {"one_per_day": false, "rooms": true,
             "frequency": ["weekly", "bi_weekly", "monthly", "once"],
             "name": true, "pad_wetness": true, "enabled": true,
             "same_day_gap_h": null},
  "hold": {"on": false, "source": null, "entity_id": null},
  "quiet_hours": [{"start": "22:00", "end": "07:00", "enabled": null,
                   "frequency": null, "schedule_id": null}],
  "schedules": [
    {"id": "0123456789ABCDEF", "enabled": true, "name": "Kitchen, weekday mornings",
     "days": ["mon", "tue", "wed", "thu", "fri"], "time": "09:00",
     "frequency": "weekly",
     "rooms": [{"id": "map1/12", "two_pass": false, "gentle": null,
                "name": "Kitchen", "kind": "room"}],
     "mode": "vacuum_and_mop", "pad_wetness": 2,
     "switch": "switch.robot_schedule_<schedule id>",
     "next_run": "2026-12-07T09:00:00+01:00",
     "robot": "own", "robot_entity": null}
  ]
}
```

| Field | Meaning |
|---|---|
| `format` | `classic_legacy` (`cleanSchedule`, 900-series and older), `classic_rooms` (`cleanSchedule2`), `prime`, or `none` when the robot reports no schedule |
| `can_create`, `cannot_create_reason` | Whether `create_schedule` can add one here; the reason is a key: `no_robot_schedule`. Always `true` on Prime |
| `limits` | What this format stores. `one_per_day`: a day holds one cleaning, and a day another schedule holds is refused unless the action says `replace_day` or, where `same_day_gap_h` is a number, `allow_same_day`. `same_day_gap_h`: the hours two cleanings on one day must be apart for `allow_same_day` (`3` on `classic_rooms`); `null`: the flag does nothing here. `enabled`: a schedule can be off and kept; a legacy day is on or absent |
| `hold` | The pause of all schedules. Classic: the robot's `schedHold`, `source` `presence_manager` or `manual` while it is on, `entity_id` the *Schedule hold* switch. Prime: on while presence-aware scheduling has switched the schedules off (the robot ignores `schedHold`), `entity_id` `null`; after a restart of Home Assistant it shows off until presence-aware scheduling switches them again |
| `quiet_hours` | Prime: the windows of the quiet-hours sensor. Classic: `[]` |
| `schedules[].id` | Prime: the schedule id. `classic_legacy`: the weekday (`mon`), one schedule per day. `classic_rooms`: the entry's days, Monday first (`mon-wed-fri`); a second entry on the same days gets `~2`. A Classic id stays when the time changes; it changes with the days, and an entry that loses a day to `replace_day` or a deleted twin changes too: read the list again after a change |
| `schedules[].rooms` | Empty: the whole home. Ids as `clean_room` and the schedule actions take them: `map/12` for a room, `map/zid_3` for a zone (`kind: "zone"`); `zid_3` when the command names no map. A zone's `name` is the zone's own: on Prime from the zones of the robot's last command, on Classic from the map's zones; `null` where none is known. A Prime room is named from its own map (since 4.9): room numbers repeat across maps. Each room also carries `two_pass` (two cleaning passes; `null` for the robot's own default) and `gentle` (gentle mode, "Careful Drive" in the iRobot app; `null` when the schedule does not say, and always on Prime) |
| `schedules[].frequency` | `weekly`, `bi_weekly`, `monthly` or `once`. On `classic_rooms` `weekly` or `once`: a one-time schedule made elsewhere is listed, `limits.frequency` says what can be created |
| `schedules[].mode` | A `cleaning_mode` key when every room shares it, else `null` |
| `schedules[].next_run` | The next run within a week, for a weekly or one-time schedule that is on; else `null` |
| `schedules[].robot` | Whose the schedule is. Classic: always `own`. Prime: `own` (it names this robot), `household` (it names no robot), `other` (it names another robot), or `null` when that cannot be told (below) |
| `schedules[].robot_entity` | For an `other` schedule whose robot is set up in Roomba+ too: that robot's vacuum entity. Else `null` |

Where `limits.rooms` is `true`, a schedule's rooms can be written as well as read:
ordered, each with its own `two_pass` and, on `classic_rooms`, `gentle`. Writing an entry and reading it back were
confirmed on a j7+, and the command the entry stores was confirmed to
start a clean there: sent to the robot it cleaned two rooms in order with
gentle mode on the first, and it ran again when the robot's own
schedule started it. On Prime `two_pass` of a room can be written too, `gentle`
cannot: the cloud format has no known field for it. On Prime the list holds every
schedule of the household, also those of another robot in it, marked `other`.
`update_schedule` and `delete_schedule` refuse an `other` schedule, as do
edits and deletions in this robot's calendar: it is changed through its
own robot or in the iRobot app. Such a schedule gets no switch, no
calendar event and no part in `next_clean` on this robot.

A Prime schedule names its robot by an id. Roomba+ tells `own` from
`other` once a schedule names this robot, which shows the ids are robot
ids. Until then every schedule that names a robot is `null` and shows on
this robot, but is changed only through the robot it names. A schedule that names no robot
is the household's, and stays changeable from each of its robots.

`404` for an unknown entry, `503` while the robot is starting: on
Classic until the robot has reported its state, on Prime until the first
schedule read.

---

## GET /care/{entry_id}/{guide}

**Applies to:** all robots

A care guide as a web page: the drawing with the part highlighted,
why, how and what not to do, in the language of the link. **No access
token**: the link is signed with the installation's own secret, and only
signed links are answered. Get one from the maintenance list, the
calendar, `event.{name}_maintenance` (`guide`) or the vacuum's
`care_guide`; it is not built by hand.

```
GET /api/roomba_plus/care/{entry_id}/{guide}?lang=de&exp=20778&sig=...
GET /api/roomba_plus/care/{entry_id}/{guide}/schema.svg?lang=de&exp=20778&sig=...
```

`guide` is an entry's `guide_id`; the drawing takes `n=1` for a guide's
second drawing (the dock beside the robot for the charging contacts).
`200` with the page (or the drawing),
`410` with a notice for an expired link, `404` for anything else.

---

## GET /household

**Applies to:** all robots

Household-wide aggregate across all configured Roomba+ robots, with a fleet-health rollup (below).

```
GET /api/roomba_plus/household?days=28
```

| Parameter | Type | Default | Range |
|---|---|---|---|
| `days` | int | 28 | 1–90 |

```json
{
  "period_days": 28,
  "total": {
    "missions": 47,
    "completed": 43,
    "completion_pct": 91.5,
    "area_sqft": 8960.0
  },
  "fleet_health": {
    "robot_count": 2,
    "robots_needing_attention": ["Roomba Upstairs"]
  },
  "robots": [
    {
      "entry_id": "abc123",
      "name": "Roomba Downstairs",
      "floor": "Ground Floor",
      "missions": 31,
      "completed": 29,
      "completion_pct": 93.5,
      "area_sqft": 6200.0,
      "health_trend": "stable",
      "battery_capacity_retention_pct": 91.2,
      "maintenance_due": false,
      "maintenance_level": "soon",
      "needs_attention": false
    }
  ],
  "floors": [
    {
      "label": "Ground Floor",
      "missions": 31,
      "completed": 29,
      "area_sqft": 6200.0
    }
  ]
}
```

`floors` is omitted when no robot has a floor label configured. `area_sqft` is null when no robot has cloud records with area data.

**Fleet health:** `fleet_health.robots_needing_attention` lists the `name` of every robot where `needs_attention` is `true` — useful for a multi-robot dashboard that only needs to surface robots that actually need a look. Per robot: `health_trend` (`"improving"`/`"stable"`/`"declining"`/`null` until enough history exists), `battery_capacity_retention_pct` (same value as `sensor.*_battery_capacity_retention`), `maintenance_due` (a part to replace that is due or overdue in the robot's maintenance entries, the ones `GET /maintenance` and the status sensor show), `maintenance_level` (the status sensor's `ok`/`soon`/`due`/`overdue`, care tasks included; `null` while the robot is starting), and `needs_attention` (`maintenance_due` OR a declining health trend). These reuse already-computed values rather than recalculating anything — the endpoint is only ever as fresh as those values already are elsewhere in the integration.

```bash
curl -H "Authorization: Bearer <token>" \
     "https://<ha>/api/roomba_plus/household?days=14"
```

---

## GET /mission/{mission_id}/explain

**Applies to:** all robots

Rule-based explanation for why a mission was (or wasn't) flagged anomalous — same logic as the `roomba_plus.explain_mission` service, exposed as REST for external tooling. `{mission_id}` accepts `latest` to explain the most recent mission regardless of whether it was anomalous. It also accepts the cloud-only `"c_{ts}"` id format that `format=records` uses for cloud-source-only rows.

```
GET /api/roomba_plus/{entry_id}/mission/{mission_id}/explain
GET /api/roomba_plus/{entry_id}/mission/latest/explain
```

```json
{
  "mission_id": "m_20260616_0912",
  "is_anomalous": true,
  "anomaly_reason": "obstacle_or_blockage",
  "pick_events": false,
  "robot_lifted": false,
  "error_code": null,
  "recommended_action": "Check for an obstacle or narrow gap the robot may be stuck navigating around."
}
```

| Field | Type | Null? | Notes |
|---|---|---|---|
| `anomaly_reason` | string | Yes — when not anomalous | `obstacle_or_blockage` / `excessive_recharge` / `dirt_spike` / `incomplete_coverage` |
| `pick_events` | bool | Never | `bbrun.nPicks` increased during this mission — independent of `anomaly_reason` |
| `robot_lifted` | bool | Never | The same value under its former name. It was called this on the reading that the counter records the robot being picked up; a field review of every increment found eight of ten with no wheel-drop reading at all, six of those inside a dock-contact window, and no increment when the robot was placed on its dock by hand. Prefer `pick_events`, which says what was measured |
| `error_code` | int | Yes | This mission's own recorded error, if any — independent of `anomaly_reason` |
| `recommended_action` | string | Yes — when not anomalous | Plain-language suggestion matching `anomaly_reason` |

`robot_lifted` and `error_code` are reported alongside `anomaly_reason`, not folded into it — a mission can be lifted and/or error-coded regardless of whether any of the four anomaly reasons also applies.

Returns `404` if `mission_id` doesn't match any recorded mission.

```bash
curl -H "Authorization: Bearer <token>" \
     "https://<ha>/api/roomba_plus/<entry_id>/mission/latest/explain"
```

---

## GET /mission/{n_mssn}/path

**Applies to:** Smart Map robots with the iRobot account · Prime

Room-granular post-hoc reconstruction of a mission's path — not pixel-accurate pose tracking. Consecutive visits to the same room collapse into a single timeline entry (arrival time, not every individual room re-entry event).

```
GET /api/roomba_plus/{entry_id}/mission/{n_mssn}/path
```

`{n_mssn}` is the robot's own mission number (`nMssn`), not the local `id` used elsewhere in this API — this endpoint is cloud-history-backed (`MissionArchive`), matching how the robot itself numbers missions.

```json
{
  "nMssn": 102,
  "path": [
    {"room": "Kitchen", "time": "2026-06-16T09:05:12Z"},
    {"room": "Hallway", "time": "2026-06-16T09:23:40Z"},
    {"room": "Bedroom", "time": "2026-06-16T09:31:05Z"}
  ]
}
```

| Field | Type | Null? | Notes |
|---|---|---|---|
| `room` | string | Never — falls back to the raw region id | Resolved from cloud region names (SMART) or RoomSegStore names (EPHEMERAL) |
| `time` | string | Never | ISO timestamp of arrival in that room |

**Gate:** Classic requires `mission_archive` (cloud enrichment). **Prime** answers from its own mission archive (up to 800 missions, filled from the cloud history at each sync) and the mission store; rooms are named as on the map. Returns `404` if `n_mssn` doesn't match any mission, or if neither source is available.

```bash
curl -H "Authorization: Bearer <token>" \
     "https://<ha>/api/roomba_plus/<entry_id>/mission/102/path"
```

---

## GET /missions/{record_id}/map.json  ·  /map.png

**Applies to:** Smart Map robots with the iRobot account

Coordinate-level coverage of one finished mission: the
official app's "Mission Cleaning Map", for every mission in your history.
The mission record must carry `pmaps_info` (from the cloud).

```
GET /api/roomba_plus/{entry_id}/missions/{record_id}/map.json
GET /api/roomba_plus/{entry_id}/missions/{record_id}/map.png
GET /api/roomba_plus/{entry_id}/missions/{record_id}/map.png?rotate=90
```

`{record_id}` is the local mission record id; `latest` resolves to the most
recent mission. It also accepts the cloud-only `"c_{ts}"` id format that
`format=records` uses for rows that exist only in the cloud, as `/explain`
does. The PNG is
directly usable as a picture-card or notification image — room outlines
(current map) plus this mission's real coverage points.

**`rotate` query parameter** *(PNG only)* — clockwise rotation in
degrees: `90`, `180`, or `270`. Omit for unrotated (default). Any other
value is treated as `0`. Useful when a Smart Map's stored orientation
doesn't match your dashboard's expected layout — no external image
processing needed. Lossless (pixel permutation, not interpolated).

```json
{
  "record_id": "m_1751623200",
  "mission_id": "01HB240BER0YBZEERTM7D3QHT8",
  "nmssn": 90,
  "pmap_id": "…", "pmapv_id": "…",
  "point_area_m": [0.1049, 0.1049],
  "coverage_mm": [[1049.0, 2098.0], …],
  "coverage_poly": [...],
  "escape_events": [{"pose": [4.4767, 0.1159, -1.5911], "event": "brush_stall_detected"}, …],
  "rooms": {"Kitchen": [[x_mm, y_mm], …], …}
}
```

`escape_events`: stuck/obstacle events recorded during this mission, if any (usually an empty list). Unlike `coverage_mm`, poses here are **not** converted to mm — they stay in the cloud's original coordinate space.

| Status | Meaning |
|---|---|
| 404 | Record unknown; record has no `pmaps_info` (a 900-series, or a record from before 3.3); or the cloud returned no coverage layer — confirmed working on both Braava jet m6 (sapphire firmware) and i-series lewis firmware (field-confirmed July 2026); if you still get this on another model family, that's the remaining open question, not something to troubleshoot on your end |
| 409 | Verification-gate mismatch — the cloud map's `map_header.nmssn` does not match the requested record; the wrong map is never served silently |
| 502 | Cloud transport failure |

Results are cached in memory for 24 h (max 10 missions) — repeated card or
browser hits cost no additional cloud call.

---

[Documentation home](README.md) · [Troubleshooting](TROUBLESHOOTING.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
