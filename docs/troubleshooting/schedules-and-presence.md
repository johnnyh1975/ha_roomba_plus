[Roomba+](../../README.md) › [Documentation](../README.md) › [Troubleshooting](../TROUBLESHOOTING.md) › Schedules, presence and demand cleaning

# Schedules, presence and demand cleaning

Presence-aware scheduling, demand cleaning and their options.

## `demand_clean_blocked` stays ON even though the robot is idle

**Applies to:** Robots with demand cleaning on

**Cause:** One of the four gates is closed.  
**Fix:** `blocking_reason` names it: the robot's state, a blocking sensor, presence, or the 6-hour gap.

Check all four gates: (1) robot cycle state — `vacuum.{name}` must be `docked` or `idle`; (2) blocking sensors — any configured blocking sensor is ON; (3) presence — all tracked persons must be away if presence mode is `away_only`; (4) minimum gap — 6 hours must have elapsed since the last demand trigger. The `blocking_reason` attribute on the sensor names the active gate.

## Demand cleaning never triggers despite being enabled

**Applies to:** Robots with demand cleaning on

**Cause:** A gate is closed, or there is no dirt baseline yet.  
**Fix:** Check `binary_sensor.<robot>_demand_clean_blocked`; on Classic make sure the iRobot account is added and some missions are recorded.

Check `binary_sensor.{name}_demand_clean_blocked` — it shows whether the robot is busy, a blocking sensor is active, or the 6-hour minimum gap has not elapsed. Also ensure cloud credentials are configured and at least 5 cloud mission records exist (check diagnostics for `region_count_active`).

## Demand cleaning triggers too often / not often enough

**Applies to:** Robots with demand cleaning on

**Cause:** The trigger multiplier sets how much dirtier than the weekday's usual level counts.  
**Fix:** Under Configure → *Demand cleaning*, lower the multiplier for more cleans, raise it for fewer.

Adjust the trigger multiplier in Configure → Demand cleaning. `1.5` (default) fires when dirt density is 50 % above the baseline for today's weekday. Lower the multiplier for more frequent triggers; raise it to require dirtier conditions. The baseline is weekday-specific — Monday's threshold is set by Monday's history — so the multiplier applies relative to each day's normal level.

## Presence-aware scheduling step not visible in options menu

**Applies to:** Every robot; the step depends on the model

**Cause:** The step needs a robot that can hold its schedule: Smart Map robots, Braava and Prime.  
**Fix:** Nothing to fix on a 900- or 600-series: they have no schedule hold.

The presence scheduling step appears for Classic robots that report `schedHold` (i, s, j, Braava m6) and for Prime robots. It does not appear for 900-series or 600-series robots.

**Prime robots take a different route to the same result.** A Prime robot carries `schedHold` in its
shadow, accepts a write to it, and runs anyway — iRobot's own app has no consumer for the field at
all. Presence scheduling therefore disables each schedule instead, which is what the app does. One
visible difference: a paused Classic schedule still looks scheduled in the iRobot app, while a
paused Prime one looks switched off. It is — but it is not what Classic does.

---

[Troubleshooting](../TROUBLESHOOTING.md) · [Documentation home](../README.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
