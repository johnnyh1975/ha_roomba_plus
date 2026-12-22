[Roomba+](../README.md) › [Documentation](README.md) › Roomba Integrations — Feature Comparison

# Roomba Integrations — Feature Comparison

> **All three columns read from source**, in November 2026.
>
> | Column | Version | How it was checked |
> |---|---|---|
> | **Roomba+** | 4.6.0; entity counts and the battery and schedule rows 4.9.0 | this repository; the entity counts come from the [generated entity list](reference/entities.md) |
> | **HA Core** `roomba` | Home Assistant 2026.10.3, `roombapy==1.9.1` | the installed component. Home Assistant 2026.11 moves it to `roombapy` 2.0.2; its entities were not re-read for that |
> | **roomba_rest980** | v1.20.0-beta4 (`ia74/roomba_rest980`) | cloned from GitHub: last commit 5 October 2026 (a licence file), version unchanged |
>
> Counts below are entity and feature counts read out of each codebase, not
> estimates. Where a row says ❌ it means the code has no such thing, not that it
> was not found.

**Applies to:** Roomba+ on Classic robots against the built-in integration and roomba_rest980, which support Classic robots only; Prime robots in the next section.

**Legend:** ✅ Supported &nbsp;·&nbsp; ⚠️ Partial / limited &nbsp;·&nbsp; ❌ Not available &nbsp;·&nbsp; ★ Best in class

---

## Prime-generation robots

**No other integration supports them.** Roomba Max, Combo/Plus 400-series and
other robots on iRobot's newer cloud protocol do not speak the local MQTT
protocol that the built-in HA integration and rest980 are built on — there is
nothing for those paths to connect to.

Roomba+ talks to iRobot's cloud instead. That is a different trade rather than a free win: it needs your iRobot
credentials and it needs internet. But it is the only option, and the
comparison below does not apply to those robots at all.

---

## Thematic overview

| Theme | Roomba+ | HA Core | roomba_rest980 |
|---|---|---|---|
| 🔌 [Setup & prerequisites](#setup--prerequisites) | Local MQTT push, auto-discovery, no extras | Local MQTT push, built-in | HTTP poll to Docker container, cloud required |
| 🗺️ [Map & rooms](#map--rooms) | Live path, floor plan with rooms, walls and doors, zone overlays, rooms found on a 900-series, per-room history | None | Static UMF floor plan + zone overlays, no live path |
| 🎮 [Control](#controls) | Room targeting, blocking sensors, favorites, sequences | Start / stop / return | Per-room staging select + cloud routines |
| 🧠 [Intelligence](#intelligence--scheduling) | Presence scheduling, demand cleaning, anomaly detection, learned per-room rhythms, mission maps | None | None |
| 📊 [Monitoring](#sensors--monitoring) | 270+ entity types across both generations: maintenance, performance, error detail | 13 entities | ~29 base sensors + dynamic room selects and favorite buttons |
| 🏆 [HA quality](#ha-integration-quality) | Platinum, 10,000+ tests, 8 languages, CI/CD | built-in, no quality scale declared | Bronze, EN only |

---

## When to choose

**Choose Roomba+ if:**
- You want to see a live map of where your robot is cleaning
- You want to clean specific rooms and zones — by name, from automations or the UI
- You want to know when each room was last cleaned, and how long it takes without the charging breaks
- You want automations that actually work: start only when everyone's away, pause when a door opens, clean again when it's dirtier than usual
- You want maintenance reminders for filter, brush, and battery
- You want the integration to keep working regardless of cloud availability or API changes
- You have an older 900-series robot and want automatic room detection without cloud
- You want the robot to catch up on overdue or extra-dirty rooms with one command, routed efficiently

**Choose HA Core if:**
- You want the simplest possible setup — installed in two minutes, no extras
- Start, stop, and check battery is all you need
- You're already using it and it meets your needs — there's no reason to switch

**Choose roomba_rest980 if:**
- You already have it running and it works for you
- ⚠️ Requires a Docker container running 24/7, cloud credentials, and a Smart Map capable robot (i/s/j-series only)

Its persistent floor plan with room boundaries, keep-out zones and obstacles
is what it is known for. Roomba+ draws the same from the same cloud data
(*Rooms map*), without the container. Moving
over: [From roomba_rest980](MIGRATING.md#from-roomba_rest980).

---

## Setup & Prerequisites

| Feature | Roomba+ | HA Core | roomba_rest980 |
|---|---|---|---|
| Connection type | ✅ Local MQTT/TLS ★ | ✅ Local MQTT/TLS | ⚠️ HTTP polling to rest980 container |
| Push vs. poll | ✅ Push ★ | ✅ Push | ⚠️ Poll every N seconds |
| External prerequisites | ✅ None ★ | ✅ None | ❌ Docker container must run 24/7 |
| Cloud-free operation | ✅ Fully local ★ | ✅ Fully local | ❌ Cloud required for map and zone features |
| iRobot cloud dependency | ⚠️ Optional — same Gigya→AWS Cognito flow | ✅ None | ⚠️ Required — same Gigya→AWS Cognito flow |
| Setup effort | ✅ Low — auto-discovery ★ | ✅ Low — auto-discovery | ❌ High — manual Docker + credential config, no auto-discovery |
| Supported models | ✅ 600–900, i, s, j, Braava m6, **and Prime-generation** ★ | ⚠️ 690, 890, 960, 980, s9+, Braava m6 | ⚠️ Smart Map robots (i/s/j-series) only |
| HA Long-Term Statistics backfill | ✅ area, duration, completions — auto-backfilled on startup ★ | ❌ | ❌ |
| Unit tests | ✅ **10,000+ tests** ★ | ✅ in the HA core suite | ⚠️ one test file, 8 tests |
| Quality Scale | **Platinum ★** | not declared in its manifest | **Bronze** (rules file present, several `todo`) |
| Translations | ✅ 8 languages, complete and enforced by a check | ✅ **38 languages ★** — it ships with Home Assistant | ⚠️ 1 |

---

## Sensors & Monitoring

| Feature | Roomba+ | HA Core | roomba_rest980 |
|---|---|---|---|
| **Entity count** | **283 entity types ★** across both generations: 165 sensors, 23 binary sensors, 44 buttons, 17 selects, 16 switches, 6 images, 7 events, 2 calendars, to-do, device tracker, vacuum; created as the robot supports them | **13**: 12 sensors, 1 binary sensor | ~51 sensor descriptions, 4 selects, 2 buttons, 1 camera |
| Battery | ✅ | ✅ | ✅ + dynamic icon + `batInfo` attributes |
| Battery cycles | ✅ | ✅ | ✅ |
| Phase / status | ✅ dedicated sensor + idle/stopped detection ★ | ⚠️ via vacuum state only | ✅ idle/stopped detection |
| Error codes | ✅ in the wording of the robot's own iRobot app (Classic or Prime), eight languages, with description, recommended action and iRobot's article ★ | ❌ | ✅ mapped text label — no raw code, description or action |
| Readiness / not-ready | ✅ | ❌ | ✅ dedicated sensor with mapped labels |
| Job initiator | ✅ ★ | ❌ | ✅ |
| Next scheduled clean | ✅ ★ | ❌ | ❌ |
| Per-mission history | ✅ 365 entries with full breakdown ★ | ⚠️ totals only: missions, successful, cancelled, failed | ❌ lifetime totals only |
| Lifetime stats (area, time, jobs) | ✅ | ✅ total cleaning time, area, average mission time | ✅ from local MQTT |
| Last mission | ✅ result, duration, rooms ★ | ✅ timestamp only | ⚠️ partial |
| Mission elapsed time | ✅ | ❌ | ✅ |
| Mission progress (%) | ✅ SMART + cloud, and Prime ★ | ❌ | ❌ |
| Mission recharge / expire time | ✅ all firmware families ★ | ❌ | ✅ |
| Maintenance — filter / brushes | ✅ hours remaining + wear rate + reset buttons ★ | ❌ | ❌ |
| Maintenance — wheel / contacts / bin | ✅ last-cleaned timestamp + reset ★ | ❌ | ❌ |
| Scrub count | ✅ | ✅ | ⚠️ |
| Navigation quality (`l_squal`) | ✅ opt-in, VSLAM robots ★ | ❌ | ❌ |
| Wi-Fi — RSSI / SNR / noise | ✅ all three, opt-in | ❌ | ✅ all three, on by default ★ |
| Bin full / present | ✅ | ✅ binary sensor | ✅ |
| Clean Base status | ✅ | ❌ | ✅ 12 state codes |
| Mop sensors — Braava m6 | ✅ 5 sensors ★ | ⚠️ tank level, dock tank level | ✅ 5 sensors ★ |
| Cloud diagnostics | ✅ 4 consolidated sensors ★ | ❌ | ❌ |
| Map learning / completeness | ✅ SMART + cloud ★ | ❌ | ❌ |
| Zone summary (clean / keep-out / observed) | ✅ SMART + cloud ★ | ❌ | ❌ |
| Raw state dump as a sensor | ❌ diagnostics download instead | ❌ | ✅ local + cloud raw dumps ★ |
| Cloud pmap sensor | ❌ | ❌ | ✅ one per saved map ★ |

> **HA Core's twelve sensors** are battery cycles, total cleaning time, average
> mission time, total missions, successful missions, cancelled missions, failed
> missions, scrub count, total cleaned area, last mission, tank level and dock tank
> level, plus one binary sensor and the vacuum's own battery. That is the whole
> set, read from its `strings.json` in 2026.10.3.

---

## Controls

| Feature | Roomba+ | HA Core | roomba_rest980 |
|---|---|---|---|
| Start / stop / pause / return | ✅ | ✅ | ✅ |
| Locate | ✅ | ✅ | ❌ |
| Fan speed | ✅ | ✅ | ⚠️ REST only |
| Send raw command | ✅ | ✅ | ✅ `action` service |
| Clean a specific room | ✅ by name or HA area ★ | ❌ | ✅ `clean` service + selects |
| Clean a specific zone | ✅ by name (`clean_zone`), or zone select + button ★ | ❌ | ✅ select per zone |
| Room and zone sharing an id | ✅ each sent as what it is ★ | ❌ | ✅ separate selects |
| Cleaning passes per room | ✅ Select, fully local ★ | ❌ | ⚠️ staging Select — stages the value, you press Start |
| Edge cleaning | ✅ Switch ★ | ❌ | ❌ REST only |
| Always finish (`binPause`) | ✅ Switch ★ | ❌ | ❌ REST only |
| Schedule hold | ✅ Switch ★ | ❌ | ❌ |
| Carpet boost — writable | ✅ Switch + fan_speed | ✅ via `fan_speed` on 980 | ❌ REST only |
| Repeat last mission | ✅ Button ★ | ❌ | ❌ |
| Evacuate Clean Base | ✅ ★ | ❌ | ❌ |
| Maintenance reset | ✅ with persistence ★ | ❌ | ❌ |
| Favorites / cloud routines | ✅ Button per favorite, **filtered to the robot it belongs to** ★ | ❌ | ✅ Button per favorite |
| Schedule create / edit / delete | ✅ by action on both generations, plus an editable HA calendar ★ | ❌ | ❌ |
| Start that waits until the battery covers the rooms | ✅ a percentage, or learned from the rooms' own use ★ | ❌ | ❌ |
| **AutoWash dock controls** | ✅ six: wash frequency, area and time intervals, dry duration, wash and dry permissions ★ | ❌ | ❌ |
| **Do Not Disturb** | ✅ write the window, switch it on now, read whether one covers this moment ★ | ❌ | ❌ |
| **Start-blocked reasons** | ✅ names the fault *and which half of the robot still works* ★ | ❌ | ❌ |
| **Pad wetness** | ✅ ★ | ❌ | ❌ |

> **HA Core's vacuum entity** advertises battery, fan speed, locate, pause,
> return home, send command, start, state and stop — read from its
> `VacuumEntityFeature` flags. It has no services of its own.

---

## Map & Rooms

| Feature | Roomba+ | HA Core | roomba_rest980 |
|---|---|---|---|
| Floor plan map | ✅ local MQTT `pose` stream ¹, and the *Rooms map* from iRobot's cloud floor plan on Smart Map robots | ❌ | ✅ UMF from iRobot cloud (static) ³ |
| Live cleaning path during mission | ✅ local MQTT `pose` stream ★; robots without it are asked for their position | ❌ | ❌ |
| Map survives HA restart | ✅ hass.storage persistence ★ | ❌ | ❌ |
| Room outline — Smart Map robots | ✅ floor plan with rooms in their own colours, walls and doors | ❌ | ✅ rendered on UMF floor plan ³ |
| Which room is being cleaned, live | ✅ advances when a travel leg ends, from the robot's own `Traveling` signal — works on firmware that emits no phase between rooms; by position where the robot reports one | ❌ | ❌ |
| Plan versus observation, told apart | ✅ `room_progress_observed` says whether the robot has been seen to move on, or the name is still the first planned room | ❌ | ❌ |
| Zones told apart from rooms | ✅ read from the robot's own `region_type`, so a zone is never commanded as a room | ❌ | ❌ |
| Room outline — 900-series | ✅ from the coverage of its missions, walls and doors drawn ★ | ❌ | ❌ |
| Zone / room selection | ✅ local via `region_id` | ❌ | ✅ select per room with real names ★ |
| Zone selection — fully local | ✅ ★ | ❌ | ❌ cloud required |
| Real room names from cloud | ⚠️ cloud credentials required | ❌ | ✅ directly from cloud pmaps ★ |
| Room names without cloud (900) | ✅ rooms found from coverage, named by you; tracked, not targeted — the robot cannot be sent to a room ★ | ❌ | ❌ |
| Keep-out zone visibility | ✅ | ❌ | ✅ rendered on map ★ |
| Observed obstacle zone overlay | ✅ orange circles | ❌ | ❌ |
| Observed zone visibility | ✅ | ❌ | ✅ rendered on map ★ |
| Per-room history | ✅ last cleaned per room, time spent, typical time over the last 10 cleans, charging excluded ★ | ❌ | ❌ |
| HA area mapping (`vacuum.clean_area`) | ✅ HA 2026.3+, Smart Map with the account, and Prime | ❌ | ❌ |
| Automatic room detection (900-series) | ✅ distance transform and watershed over the coverage of three or more missions ★ | ❌ | ❌ |
| Door-width calibration | ✅ ★ | ❌ | ❌ |
| xiaomi-vacuum-map-card support | ✅ `calibration_points` + `rooms` on both map entities, and a Roomba+ platform in the card ★ | ❌ | ✅ calibration + rooms on floor plan ★ |
| **Prime-generation map** | ✅ floor plan with walls, doorway cut-outs and furniture; live coverage and trajectories composited over it ★ | ❌ no support for these robots | ❌ no support for these robots |
| **Stable room ids** | ✅ renaming a room in the iRobot app does not break a saved card configuration ★ | ❌ | ❌ names only |
| **Several maps, zones follow the selected one** | ✅ ★ | ❌ | ⚠️ one sensor per saved map, no selection |

---

## Intelligence & Scheduling

| Feature | Roomba+ | HA Core | roomba_rest980 |
|---|---|---|---|
| Presence-aware scheduling | ✅ `PresenceManager`, both generations ★ | ❌ | ❌ |
| Blocking sensors (prevent start) | ✅ configurable queue / abort ★ | ❌ | ❌ |
| Demand cleaning (dirt threshold) | ✅ Smart Map with the account, and Prime ★ | ❌ | ❌ |
| Weekday-aware dirt baseline | ✅ ★ | ❌ | ❌ |
| Optimal clean window sensor | ✅ ★ | ❌ | ❌ |
| Mission anomaly detection | ✅ ★ | ❌ | ❌ |
| Stuck pattern time-correlation | ✅ Event when the same spot and time recur ★ | ❌ | ❌ |
| Robot health score (0–100) | ✅ from battery, navigation, trend, anomalies and stuck rate ★ | ❌ | ❌ |
| Self-calibrating maintenance thresholds | ✅ ★ | ❌ | ❌ |
| Performance sensors (speed, dirt density, coverage) | ✅ cloud, opt-in ★ | ❌ | ❌ |
| Wear rate anomaly detection | ✅ ★ | ❌ | ❌ |
| Mission log REST API | ✅ ★ | ❌ | ❌ |
| Per-mission records (cloud + local) | ✅ unified schema ★ | ❌ | ❌ |
| Mission history export / import | ✅ ★ | ❌ | ❌ |
| Self-calibrated per-room cleaning rhythm | ✅ Smart Map with the account, and Prime ★ | ❌ | ❌ |
| One-call overdue/dirty-room cleaning, route-optimized | ✅ Smart Map with the account, and Prime ★ | ❌ | ❌ |
| Mission cleaning maps (per-mission coordinate replay) | ✅ Smart Map with the account ★ | ❌ | ❌ |
| Dirt ↔ external-sensor correlation (opt-in, local) | ✅ Smart Map with the account, and Prime ★ | ❌ | ❌ |
| Cleaning schedule as native HA calendar | ✅ editable, both generations ★ | ❌ | ❌ |
| Maintenance tasks as native HA to-do list | ✅ both generations, with care guides ★ | ❌ | ❌ |
| Coverage analytics on Smart Map robots that send no position | ✅ from the cloud's data ★ | ❌ — no coverage analytics at all | ❌ |

---

## HA Integration Quality

| Feature | Roomba+ | HA Core | roomba_rest980 |
|---|---|---|---|
| Quality Scale | **Platinum ★** | not declared in its manifest | **Bronze** — self-declared; `quality_scale.yaml` marks `config-flow-test-coverage`, `test-before-configure`, `test-before-setup`, `has-entity-name`, `unique-config-entry`, `docs-installation-instructions`, `docs-removal-instructions` as `todo`, even within Bronze tier |
| `async_migrate_entry` | ✅ v1→v25 ★ | ✅ | ❌ |
| `reconfiguration-flow` | ✅ ★ | ✅ | ❌ |
| `icon-translations` | ✅ 252 entity icons ★ | ✅ | ❌ |
| `stale-devices` | ✅ ★ | ✅ | ❌ |
| `strict-typing` | ✅ ★ | ✅ | ❌ |
| Device triggers | ✅ 13 triggers ★ | ❌ | ❌ |
| Repair Issues | ✅ 17 issue types ★ | ❌ | ❌ |
| Diagnostics download | ✅ map + zone + cloud + robot profile ★ | ⚠️ basic | ❌ |
| Multi-robot support | ✅ BLID-based, separate stores per entry ★ | ✅ | ⚠️ one container per robot |
| Integration tests | ✅ 10,000+ pytest tests ★ | ✅ | ❌ |
| GitHub Actions CI | ✅ ★ | ❌ | ✅ push + PR + nightly hassfest + HACS validation |

---

## Notes

**¹ Roomba+ map approach** renders in-process, with no external container, from the robot's own position over the local connection. A Smart Map robot that sends no position is asked for it about once a second while it cleans; one that does not answer shows the last mission's coverage from iRobot's cloud. Smart Map robots get the floor plan with their rooms under the path. The map survives a restart. How it works: [How the maps are drawn](explanations/maps.md).

**² roomba_rest980 controls:** Cleaning passes are exposed as a staging `CleanRoomPasses` Select entity — one per room and one per zone. Selecting "One Pass" or "Two Passes" stages the value locally but does NOT send a command to the robot; cleaning only begins when the user presses Start. Edge cleaning, always finish, and carpet boost have no HA entity at all — REST API only.

**³ roomba_rest980 map approach** fetches the iRobot cloud UMF floor plan and renders it as a static `CameraEntity` using Python/Pillow. The map shows the stored floor plan — not the live cleaning path. Keep-out zones and robot-learned obstacle zones are overlaid on the floor plan. Cloud credentials and a trained Smart Map are required. Supports `calibration` and `rooms` attributes for xiaomi-vacuum-map-card.

**⁴ ha-rest980** (jeremywillans/ha-rest980) is a separate project from roomba_rest980. It used the rest980 Node.js container as middleware to provide a live cleaning path, but has been broken since firmware 3.20+ removed local `pose` reporting.

**⁷ Prime-generation rows** are marked ❌ for HA Core and roomba_rest980 because
neither supports those robots at all — they speak only the local MQTT protocol,
and a Prime robot has none. Verified against `ia74/roomba_rest980` v1.20.0-beta4:
no reference to the newer cloud protocol anywhere in the component.

**⁵ iRobot / Picea Robotics cloud** — iRobot was acquired by Picea Robotics in January 2026. Both Roomba+ and roomba_rest980 use the same Gigya→AWS Cognito authentication flow against iRobot's API endpoints.

**⁶ roomba_rest980 repo also bundles `runjailed`**, a separate, unrelated side-project (not part of the HA custom component, not invoked by it) documenting a root-access exploit for `lewis`-firmware (i/j-series) robots via an MQTT input-sanitization vulnerability. It is out of scope for this comparison — included here only for completeness, since it ships in the same repository. No part of Roomba+ relies on, recommends, or interacts with this.

---

[Documentation home](README.md) · [Troubleshooting](TROUBLESHOOTING.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
