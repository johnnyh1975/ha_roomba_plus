[Roomba+](../../README.md) › [Documentation](../README.md) › [Troubleshooting](../TROUBLESHOOTING.md) › Sensors, status and maintenance

# Sensors, status and maintenance

Sensors that show Unknown or an unexpected value, the status, and the maintenance countdowns.

## `filter_last_replaced` / `brush_last_replaced` shows Unknown

**Applies to:** Classic robots

**Cause:** Nothing has been reported replaced yet.  
**Fix:** Mark the part done once (button, list or `roomba_plus.maintenance_done`).

These sensors are Unknown until the first reset is performed. Press the reset button on the device page or call the reset action to populate them.

## Wear Intelligence sensors show Unknown

**Applies to:** Classic robots

**Cause:** A wear rate needs 3 days of missions since the last reset.  
**Fix:** Wait; they fill on their own.

Wear sensors need at least 3 days of mission data since the last reset to calculate a meaningful rate. They populate automatically.

## `optimal_clean_window` shows Unknown

**Applies to:** Robots with presence scheduling on

**Cause:** It needs 5 completed missions since setup.  
**Fix:** Wait; it updates after the next mission end.

Requires at least 5 completed missions since integration setup. Updates automatically within minutes of the next mission end once 5 missions have recorded.

## Mission log sensors show Unknown after upgrading

**Applies to:** Every robot

**Cause:** The mission log fills from now on.  
**Fix:** Wait for the first finished mission.

The mission log is populated going forward only. Streak, completion rate, and area sensors will be Unknown until the first mission completes after upgrading — this is expected.

## `last_error_code` shows a stale error after the robot has recovered

**Applies to:** Every robot

**Cause:** The last error stays until a mission ends well.  
**Fix:** Run a mission; if it stays, restart Home Assistant.

The error state clears automatically when the next mission completes successfully. If it persists, restart HA to force re-reading the mission log from storage.

<a id="recent-cleaned-area--cleaning-time-show-lower-values-than-expected"></a>
## Missions – Area cleaned / Cleaning time (30 days) show lower values than expected

**Applies to:** Classic robots with an iRobot account

**Cause:** iRobot's cloud gives about the last 30 missions, not a lifetime total.  
**Fix:** Nothing to fix; `source: recent_mission_window` says so. *Total missions* is a lifetime count.

These sensors aggregate data from the iRobot API window (~30 recent missions). The iRobot API does not expose a lifetime accumulator for area or time — the `source: recent_mission_window` attribute documents this. The **total missions** sensor is different: it reads the lifetime counter embedded in every cloud record.

## Dock contact / Wi-Fi channel / optical dirt detection sensors aren't showing up at all

**Applies to:** Classic robots

**Cause:** They are created disabled, and some exist only on some series.  
**Fix:** Device page → entities → filter *Diagnostic* → enable them.

These (and most other diagnostic-category sensors) are disabled by default to keep the entity list manageable — they don't show as `Unknown`, they simply aren't enabled. Go to the device page → entity list → filter by "Diagnostic" → enable the ones you want. Availability also depends on your robot's series: navigation landmark quality is 9-series only, optical/piezo dirt detection and dock contact counters are i/s-series only.

## Self-calibrating filter/brush thresholds: when do they activate?

**Applies to:** Classic robots

**Cause:** An interval is learned after two replacements of the part.  
**Fix:** Until then the series value or your hour option applies; `learned_maintenance` in the diagnostics shows what was learned.

After two or more resets of a given component, Roomba+ computes the median interval between resets and uses that as the effective threshold. Until two resets have been performed, the configured threshold is used. The learned values are visible in diagnostics under `learned_maintenance`.

## Mission anomaly detection

**Applies to:** Classic robots

**Cause:** The baseline is your robot's usual mission, so a single-room clean can look unusual.  
**Fix:** Nothing to do: it takes two unusual missions in a row, and clears with the next normal one.

**"Unusual cleaning patterns" Repair Issue fires for normal short cleans**

The anomaly detection uses your robot's personal performance history as the baseline. If the flag fires for a normal targeted single-room clean, the single-room area is far smaller than your typical full-home baseline — which is technically correct. The issue self-resolves: if the next mission is normal, the counter resets and the issue clears. Two consecutive anomalous missions are required to fire the issue.

## The status says "No contact"

**Applies to:** Classic robots

**Cause:** Nothing has arrived from the robot for over an hour: flat battery off the dock, a dock without power, or out of Wi-Fi range.  
**Fix:** Put it on a powered dock in Wi-Fi range. *Connected* says the same within five minutes.

The robot has not sent anything for over an hour. Every other entity is
still showing whatever it last reported, which can be days old — a
battery percentage from before the robot went quiet looks exactly like a
live one.

Usual causes: the robot is off its dock with a flat battery, the dock has
no power, or it is out of Wi-Fi range. The connectivity binary sensor
tells you the same thing sooner, within five minutes; the status waits an
hour so a brief dropout does not rewrite it mid-mission.

## The status says "Charging mid-mission"

**Applies to:** Every robot

**Cause:** The robot went back to top up and will carry on.  
**Fix:** Nothing to fix.

Normal. The robot returned to top up and will resume. It is distinguished
from plain charging because an automation reacting to "docked" or
"charging" would otherwise fire in the middle of a clean.

---

[Troubleshooting](../TROUBLESHOOTING.md) · [Documentation home](../README.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
