[Roomba+](../../README.md) › [Documentation](../README.md) › [Development](README.md) › Diagnostics

# The diagnostics download

What the download is built for, what must never be in it, and how to read the fields that mislead.

**Applies to:** all robots. A robot reached through the cloud gets `_prime_diagnostics`, one on the local network
`_classic_diagnostics`. What users should know before they send one is in [Data and privacy](../DATA_PRIVACY.md#what-is-in-a-diagnostics-download).

| You want to … | |
|---|---|
| add a section or a field | [Before you change something](#before-you-change-something) |
| know what must not be in it | [Nothing private leaves](#nothing-private-leaves) |
| read a download somebody sent | [How to read it](#how-to-read-it) |
| change what is recorded of a mission | [The last mission is recorded by itself](#the-last-mission-is-recorded-by-itself) |

## Before you change something

| To change … | Where | Tests |
|---|---|---|
| what is taken out | `_redact_secrets_everywhere`, `_redact_values`, `_SHADOW_REDACT` in [`diagnostics.py`](../../custom_components/roomba_plus/diagnostics.py) | `TestCredentialsNeverReachTheDump`, `TestTheBlidSurvivesNowhere`, `TestTheRobotsAddressStaysOut` in [`test_diagnostics.py`](../../tests/test_diagnostics.py) |
| a section for a cloud robot | `_prime_diagnostics` in [`diagnostics.py`](../../custom_components/roomba_plus/diagnostics.py) | `TestCloudOnlyDiagnostics`, `TestTheWholeDownload` in [`test_diagnostics.py`](../../tests/test_diagnostics.py) |
| a section for a local robot | `_classic_diagnostics` in [`diagnostics.py`](../../custom_components/roomba_plus/diagnostics.py) | `TestTheWholeDownload` in [`test_diagnostics.py`](../../tests/test_diagnostics.py) |
| the room and position sections | `_room_tracking_summary`, `_position_chain` in [`diagnostics.py`](../../custom_components/roomba_plus/diagnostics.py) | `TestAFailedAlignmentSaysWhy`, `TestLivePositionInThePositionChain` in [`test_diagnostics.py`](../../tests/test_diagnostics.py) |
| what the recording of the last mission holds, and when it begins and ends | `LastMission` in [`last_mission.py`](../../custom_components/roomba_plus/last_mission.py), `MissionRecording` in [`mission_recorder.py`](../../custom_components/roomba_plus/mission_recorder.py) | [`test_last_mission.py`](../../tests/test_last_mission.py), [`test_mission_recorder.py`](../../tests/test_mission_recorder.py) |

Ask of each new section whether the other kind of robot has it too. Most need nothing but the runtime data, and the state of
a cloud robot has the same shape: `prime_reported_state`.

## Nothing private leaves

The file is made to be put into a public issue.

### Everything is cleaned once more on the way out

`async_get_config_entry_diagnostics` cleans the finished file, whatever section a value came from:

1. **By name.** Every key that sounds like a password, token, key or hash goes, seen before or not.
2. **By content.** The robot's id goes from every text, and so does everything that looks like a MAC address. Map ids contain the robot's id.

Both are needed: a map id has no telling name, and an address of the cloud no telling content. A new section
is covered without its author thinking of it.

**Tried before:** a list of keys, applied by each section itself. A password hash and the robot's id got out.

**Code:** `_redact_secrets_everywhere`, `_redact_values` in [`diagnostics.py`](../../custom_components/roomba_plus/diagnostics.py).

### Positions only with debug logging

The path of a mission is the floor plan of a home. The path and the robot's place are only in the file while debug
logging is on for Roomba+. Otherwise it says that they exist and how to get them. Counts, angles and shares are
always there.

**Code:** `_withheld_unless_debug`, `_classic_map` in [`diagnostics.py`](../../custom_components/roomba_plus/diagnostics.py).

### A payload nobody knows is shown by its shape

`_shape_of` gives keys and types, numbers, and texts cut to eight characters. Of an object of roombapy-prime it gives the types
only, since a room event holds the corners of an area.

**Code:** `_shape_of` in [`diagnostics.py`](../../custom_components/roomba_plus/diagnostics.py).

## What it knows from before

Three things are kept in memory while Home Assistant runs, because one file has to answer what otherwise takes a second question:

| Kept | Why |
|---|---|
| the last 12 commands Roomba+ sent | the robot's `lastCommand` has only what reached it. If a command did nothing, the question is whether it was sent at all |
| the last 300 log lines, and up to 50 warnings and errors, each once with its count | what went wrong before. One line repeated every minute does not push the first error out |
| code that has never worked | see below |

`ok` on a command means that the cloud or the robot has taken it, not that it was carried out. False means that nobody confirmed it. It
may have arrived all the same, so nothing is sent again because of it.

The log lines are those Home Assistant writes anyway. For more there is the action `debug_capture_start`, which turns debug logging on for a
while. Lines are cleaned like the rest of the file: by key, and by value for ids, addresses, mail addresses and long codes.

**Code:** [`command_record.py`](../../custom_components/roomba_plus/command_record.py), [`log_ring.py`](../../custom_components/roomba_plus/log_ring.py), [`debug_capture.py`](../../custom_components/roomba_plus/debug_capture.py).

### What has never worked is a fault

A cloud that does not answer once is no reason for a warning, so such failures go to the debug log. That also hides a wrong name in our own
code: it fails every time and looks like "there is nothing here". So the places that read from the cloud count their failures. One that has failed
twice and never worked writes a warning, once, and is in the diagnostics.

**Seen on:** six faults in four days, each found by a user who missed something: empty sensors, no buttons for favorites, an empty calendar.

**Code:** `record_failure`, `record_success` in [`structural_failures.py`](../../custom_components/roomba_plus/structural_failures.py).

## The last mission is recorded by itself

Whoever sees that a mission went wrong sees it afterwards, when it is too late to start a recording. So each robot's mission is
recorded as it runs, with the same class and the same list of fields as the action `mission_recording_start`, and the newest one is kept.

- **By the robot's own word.** It begins when the robot opens a mission (`cycle`) and ends ten minutes after the robot closed it. What Roomba+
  makes of the messages does not count: that may be what went wrong. The ten minutes cover the decision about the end, and a pause between
  two rooms cleaned one after another, which then stay in one recording.
- **From the state before.** `initial` is the state that the first message changed, so that a replay sees the mission start. On Prime the
  timeline can come first; what came in the two minutes before belongs to it. If Roomba+ was loaded during the mission, `from_start` is false.
- **In a file of its own**, written once at the end, on unload and when Home Assistant stops. After a restart in the middle of a mission,
  the part after it replaces the part before.
- **Nothing is sent.** "Share the last cleaning" gives the file to an administrator, by a link signed for 30 minutes, and opens the bug
  report with model and versions filled in. The form takes the file in "What happened": a field with `render` takes none.

Switching the option off deletes the file.

**Code:** `LastMission`, `issue_url`, `LastMissionView` in [`last_mission.py`](../../custom_components/roomba_plus/last_mission.py),
`async_step_share_last_mission` in [`config_flow.py`](../../custom_components/roomba_plus/config_flow.py).

## A section says why it is empty

An empty list has many causes: nothing there, not read, not asked, looked for in the wrong place. The section says which, and
where it looked (`source`).

A section that fails reports its failure and does not stop the download, which is wanted most when something is
broken. An entry whose setup failed gets one too, with what the entry holds and the last log lines.

A section shows what the integration uses, not a second calculation of it: that could succeed where the real one fails.

**Tried before:** the favorites of a Classic robot were looked up in the Prime list and read 0, while six buttons worked.

**Code:** `_favourites_diagnostics`, `_prime_room_last_settings`, `_build_diagnostics` in [`diagnostics.py`](../../custom_components/roomba_plus/diagnostics.py).

## How to read it

| Field | Read it like this |
|---|---|
| `last_update_success` | the last message was good. It stays true when no more come, so look at `push_freshness` |
| `push_freshness` | time since the last message, on Prime for each stream. None after a restart is normal for a robot that stands on its dock |
| `robot_cloud_connection` | whether the robot itself is connected. No messages and `false` here: its Wi-Fi. No messages and `true`: our side |
| `irbt_topic_prefix_present` | `false`: no live map and no timeline, while everything else works |
| `topic_prefix_matches_robot_deployment` | `false`: commands are confirmed and ignored. The robot has moved to another part of iRobot's cloud |
| `sent_commands` | what Roomba+ sent. `ok` means that it was confirmed, not that the robot did it. The robot's `lastCommand` is what it received |
| `mission_data_shape` | empty until the first mission after a restart |
| `cloud: null` on a Prime robot | normal, that section belongs to Classic |
| `pmap_versions`, `version_for_room_commands` | the versions the cloud has for each map, and the one a room command would carry now: [The version must be the one the robot committed to](room-commands.md#the-version-must-be-the-one-the-robot-committed-to) |
| `aligner_aligned: false` | no fault in itself. A robot without positions cannot be aligned, its rooms still work, only the drawn map has no outlines |
| `outline_points`, `door_markers`, `missions_with_traversals` | what the alignment had to work with. The first 0 says where it stopped |
| `requested_path_turn_deg` | what a mission starting now gets. `requested_path_turn_in_picture_deg` is the turn of the path shown |
| `last_mission_room_events` | `cleaned` are the rooms for the history, `finished` those that count for the end and the times: [A room reached is not a room cleaned](rooms.md#a-room-reached-is-not-a-room-cleaned) |
| `has_timeline` | `false`: the cloud's report has not come. A missing room list then does not mean that no room was cleaned |
| `elapsed_run_min: 0` after a mission | the phases do not reach the timer |
| `room_progress_observed` | `false`: the room display has never moved |
| `nav_telemetry` | the robot writes it after a mission, so during one it is usually that of the mission before. The section says which |
| `prime_schedules` | `count` is what Roomba+ read, `raw_count` what the cloud sent. They should be the same |
| `never_succeeded` | code that has failed each time it ran. Empty is good |
| `vendor_capabilities` | what iRobot's app offers on this robot. Nothing is switched by it |
| `withheld_features`, `robot_capabilities` | what this robot is not offered and why, and what it is |

**Seen on:** a robot parked since the restart, taken for a dead connection; two i7+ whose telemetry was read as that of the running
mission; a map on the screen while the download said there was none.

---

[Development](README.md) · [Prime robots](prime-robots.md) · [Classic robots](classic-robots.md) · [Documentation home](../README.md)
