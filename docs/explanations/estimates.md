[Roomba+](../../README.md) › [Documentation](../README.md) › Progress and time estimates

# Progress and time estimates

How mission progress, the current room and the remaining time are worked out, and why they are estimates. Using them from a script (`plan_clean`, estimate quality, why a room taught nothing): [Scripts and Assist](../guides/scripts-and-assist.md).

**Applies to:** Smart Map robots with the iRobot account · Prime · 900-series where Roomba+ has found areas. A 600-series has no rooms.

## Mission progress

**Applies to:** Smart Map robots with the iRobot account · Prime · 900-series with areas

`sensor.{name}_mission_progress` is the mission's progress in percent, from per-room time estimates and the mission's effective time. It survives a restart of Home Assistant.

**Effective time.** `elapsed_run_min` is `mission_duration_min` (time since the mission started) minus `recharge_min`, the time the robot spent recharging mid-mission, and minus the time a Classic robot stood paused or stuck. Where the robot gives the minutes of a recharge itself, they are used; otherwise Roomba+ times the stretch on the dock while the robot reports that it is recharging, minute by minute as it charges. Emptying the bin or waiting with a full one is not a recharge. Driving between rooms counts as cleaning time. `mission_duration_min` and `recharge_min` are attributes too.

**Where the per-room estimates come from**, in order:

1. how long the room took your robot, once it has at least three runs of it in the mission's cleaning mode: averaged over those runs. The same room on the same robot takes about the same time each day, and iRobot's figure for it can be a third short or nearly double;
2. iRobot's own estimate for the room, where the cloud offers one. On Prime there is one per set of cleaning settings, and Roomba+ takes the one for the settings the room is cleaned with in this mission; the diagnostics list them all (`prime_time_estimates`);
3. how long the room took your robot over fewer runs;
4. a whole-house average divided by the rooms of this mission, a last resort and a poor one.

**The time outside the rooms.** Leaving the dock, the drives between rooms and the way home are in no room's figure. Roomba+ learns this time for your robot from the iRobot account's room timeline: what each mission took without its recharges, less the time in its rooms, as the median of the recent missions. Until a mission has taught it, it is three minutes. It is added once per mission to the progress, to the estimate a mission is recorded with, and to the total of `plan_clean`.

A robot that decides its number of passes while running (auto pass mode) gets no estimate from the cloud: there is nothing to forecast before the run. It relies on the second source, and until a room has been measured, the percentage and `estimated_remaining_min` fall back to the robot's average mission length. A room without a figure from the cloud may gain one: iRobot builds its estimates from cleaning history.

Attributes: `current_room`, `current_room_source`, `next_room`, `elapsed_run_min`, `estimated_remaining_min`, `room_sequence`, `mission_duration_min`, `recharge_min`.

## The current room

**Applies to:** Smart Map robots with the iRobot account · Prime · 900-series with areas; by position only on robots that report or are asked for it

**The room follows the robot, not the clock**, where Roomba+ can tell where the robot is. Otherwise it is worked out from the elapsed time against the room estimates, and a room that takes longer or shorter than estimated moves the value on while the robot has not.

**From the position.** A robot that reports its position, or answers when asked for it, is placed in a room where that can be done: a Smart Map with rooms in the cloud, or a 900-series floor Roomba+ has divided into areas.

- A room counts once the robot has stayed in it for 15 seconds while cleaning, so crossing a doorway or a hall changes nothing.
- The display then follows the robot in its own order, `room_completed` fires for the room it left, and the countdown covers the rest of that room and the rooms not yet entered. A whole-home run lists the rooms as the robot enters them.
- A zone clean on a Smart Map is followed zone by zone, by the outline of each zone in the cloud map. Two zones in one room are told apart; a zone the robot crosses on the way does not count.
- While positions arrive, phase changes and estimates do not move the room; when they stop for a minute, they take over again. A whole-home run has no plan for them to move on to, so the last room a position confirmed stays on display, marked `last_position`.

The diagnostics show the rooms seen by position (`rooms.tracking.visited_rooms`, `position_room`).

**From the cloud's room events.** On Smart Map robots with the account and on Prime, the robot's own timeline says when it moves to the next room, and that moves the display too. On Prime:

- The room shown is the one the robot reports: the room it is in, or the one it is driving to. The estimates decide only until its first report, and after that only the remaining time.
- A drive through another room on the way, relocalising, a pad wash and the drive to the dock do not move it.
- `room_completed` does not follow the display: it fires when the robot reports the room as done and has left it.
- A room clean started in the iRobot app gets its plan when it starts, from the rooms of the command that started it, as on Classic.
- A run with no rooms in its command, such as a whole-home clean or one started on the robot, has no plan. The rooms the timeline names become the list, in the order the robot enters them, without a forecast of the rooms still to come and so without a remaining time.

**From the robot's drives.** A Smart Map robot without positions reports when it is driving rather than cleaning. A drive that ends after the robot cleaned in a room moves the display to the next planned room.

- The drive off the dock in the mission's first minute and a drive home (sent home, to recharge, after the mission) do not count.
- A drive inside a room looks the same as one into the next, so the display can run ahead. With the iRobot account, the mission record takes its rooms from the cloud's room events afterwards.
- With the account, Roomba+ also compares each mission's drives with the room changes in the cloud's timeline. When the drives clearly outnumber the room changes in two missions in a row, they stop moving the room, and the phase and the estimates decide; two missions in a row that agree again bring the drives back. A mission with a single room in the timeline, such as one cut short, counts only when the drives disagree with it. The diagnostics show the decision and the missions behind it (`rooms.tracking.travel_route`).

On Classic, the room a mission ends in has no next room to move on to; its `room_completed` fires when the mission ends, if the robot cleaned there, the room was not skipped, and the robot finished the mission itself: not when it was stopped or sent home, ended with an error, or got stuck and gave up.

A new start command while a mission runs replaces its room plan. If the progress ever sticks on a room the robot has finished, `roomba_plus.advance_room` moves it on.

`current_room_source` says which path produced the room:

| Value | Meaning |
|---|---|
| `position` | the room the robot's position puts it in; on Prime the room the robot reports being in or driving to |
| `last_position` | the last room a position confirmed; positions have not arrived for a minute, so the room no longer follows the robot |
| `estimate` | elapsed time against the room estimates, also after a skip or a drive moved the room on without a position |
| `mission_timer` | the mission timer's own value, when no estimates exist: the first planned room, or the room a report moved it to (`room_progress_observed: true`) |

An automation that should act only on a verified room can check the source.

## Progress is an estimate, not coverage

**Applies to:** all robots with mission progress; area on robots that report it

`sensor.{name}_mission_progress` has two modes, and neither measures how much floor has been cleaned:

- **With a planned room order**: rooms completed against rooms planned, and the time against the rooms' estimates and the time outside the rooms.
- **Without one** (a whole-home run): the time against the whole home: the estimates of every room of the active map and the time outside the rooms. Where a room has no estimate, the mean of the robot's whole-home runs without their recharges; without those, the mean of all its missions.

Time on the dock to recharge in the middle of a mission does not count, and while the robot recharges the figure holds.

The second is the common case on Prime, and it is convincing: it climbs at a steady rate and reads exactly like measured progress. It is arithmetic on the clock.

**It stops at 99 while the robot cleans.** Only the robot knows when it is done. When it drives home or charges after its work, the sensor shows 100 and keeps it until the next mission starts; a mission that was stopped keeps what it had reached. If the phase gets stuck, which can happen on the cloud's side, it stays at 99.

**Area is a different measurement.** `sensor.{name}_area_cleaned_today` sums the day's covered area and resets at midnight; `sensor.{name}_last_mission_area` is the area of the last finished mission. On some robots the area stays at zero while progress climbs; 600-series robots report no area at all. The unit follows **your Home Assistant unit system**, square feet or square metres; the iRobot account's own "Metric Units" switch is not in the data the robot sends.

---

[Documentation home](../README.md) · [Troubleshooting](../TROUBLESHOOTING.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
