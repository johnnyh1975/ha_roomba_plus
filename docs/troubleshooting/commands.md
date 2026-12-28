[Roomba+](../../README.md) › [Documentation](../README.md) › [Troubleshooting](../TROUBLESHOOTING.md) › The robot does not do what you asked

# The robot does not do what you asked

A start, a room clean or a command that is accepted and then nothing happens, or something else happens.

## I want to clean one zone on demand, and the app no longer lets me

**Applies to:** Prime robots

**Cause:** The iRobot app dropped zone favorites; it offers rooms only.  
**Fix:** Use `roomba_plus.clean_zone` with the zone's name or id.

The iRobot app dropped zone favorites — rooms only. Use
`roomba_plus.clean_zone` instead:

```yaml
action: roomba_plus.clean_zone
target:
  entity_id: vacuum.your_robot
data:
  zone_name: ["Clean Kitchen"]      # or zone_id: ["100"]
```

Names come from the map bundle's `cleanZones` layer — the same names the
map card shows. If a zone has no name there, use its numeric id.

An unknown name raises an error listing the ones that exist, rather than
skipping it silently: a partial clean looks like a successful one.

## The robot accepts a room clean, then sits on the dock

**Applies to:** Smart Map robots

**Cause:** Error 224: the robot could not place itself on the map it was asked to clean, usually because it stands on another floor.  
**Fix:** Carry it to the map's floor first; pick the right map (the zone select of that map on Classic, the **Map** entity on Prime). With one map, let the robot re-learn it in the iRobot app.

The log shows the command accepted and no mission started, with
`error=224` — a localisation failure. The robot could not work out
where it was on the map it was asked to clean.

**If you have more than one map**, that is the usual cause: a robot can
only clean the map it is standing on. A room or zone command goes to the
map the room belongs to, so a robot standing on another floor, or
outside the area a map covers, answers with 224. Carry it there first.
Roomba+ cannot check this beforehand on a Classic robot, which does not
report the map it is on; the log names the map the robot was last sent
to when the two differ.

- **Classic:** every map has its own zone select. The one of a map that
  is not the most recently edited is created disabled and named
  "(inactive)"; enable it to pick rooms of that map. The rooms map
  shows the map of the last command.
- **Prime:** the **Map** entity. Leave it on "follow robot" unless you
  deliberately want a different map; picking one overrides what the
  robot reports.

**If you have one map**, 224 means the robot genuinely could not
localise: it may have been moved while docked, or the map may need
re-learning in the iRobot app.

After three refused room cleans in a row, a notice under Settings → System →
Repairs says so on a Classic robot. It goes once a room clean runs again.

## `smart_start` queues forever / never starts

**Applies to:** Every robot with blocking sensors

**Cause:** A blocking sensor is still on.  
**Fix:** Check the sensors in `binary_sensor.<robot>_start_blocked`'s `blocking_entities`; react to `roomba_plus_start_timeout` to alert or retry.

Check that the blocking sensors are reporting correctly. Unavailable or unknown sensors do not block; `unreadable_entities` on the same sensor names them. If the queue expires, `roomba_plus_start_timeout` is fired — automate on this event to alert or retry.

## The robot accepts a command and does nothing

**Applies to:** Every robot

**Cause:** The robot took the command and could not act on it: a cliff sensor fired, it is away from its dock without a camera, it is paused, or its state is frozen.  
**Fix:** Read the readiness sensor and the warning Roomba+ logs about 20 seconds later; then move it off the dark rug, send it home first, resume before a room clean, or power-cycle it.

No error, no phase change, no mission. The command appears to have been
received — and in fact it was.

Home Assistant logs a warning about twenty seconds later saying no
mission started, with the readiness value. Three situations
produce this:

**The readiness sensor reads "Cliff".** A cliff sensor has decided the
floor is a drop-off, and the robot will not move until it is physically
picked up and put somewhere else. A reboot does not clear it — the
sensor reads the same surface again within a minute.

This does not need an actual drop-off. **Dark patterned rugs trigger it**
— reported on an i3+, reproducible on the same rug every time. If the
robot is stopped on a dark floor and refuses every command, move it by
hand.

**A room clean sent while the robot is away from its dock.** Cameraless
i-series robots (i3, i3+) use the dock as their localisation reference.
Away from it the robot does not know where it is relative to the map, so
it cannot navigate to a region — only a plain whole-house clean works.
The official iRobot app behaves the same way.

Send the robot home first, or use a plain start.

**A stale map version.** Rare, and the integration resolves the map
version at send time to avoid it.

**A room clean sent while the robot is PAUSED**. A paused
robot refuses a region-targeted start and takes `resume` from the same
state instantly. This is not about localisation: it was tested
deliberately on a robot with its best localisation reading in weeks, and
it still refused. Resume the mission first, or stop it and send the room
clean from idle.

> ⚠️ **You will get no warning for this one.** The twenty-second watcher
> asks whether a mission started, which is only the right question when
> none was running — a paused robot already has an open cycle before and
> after the command, so a swallowed one looks exactly like success.
> Detecting it needs a signature of what acceptance looks like, and no
> accepted region start from a paused robot has ever been recorded to
> compare against.

**No reason, and the iRobot app cannot start it either.** When the
warning says the robot gave no reason (`notReady` and `error` both 0)
and none of the situations above applies, try a start from the iRobot
app. If that fails too, the robot has stopped acting on commands while
still reporting its state, from any app; nothing on the Home Assistant
side changes that. Pressing CLEAN on the robot, or restarting it, does.
If the app can start it and Home Assistant cannot, it is on our side:
download the diagnostics and open an issue.

**The robot has been ignoring everything for hours or days.** A different
fault that looks identical from Home Assistant, and it has its own
section: see [A Prime robot that says it is cleaning and is
not](cloud-and-prime.md#a-prime-robot-that-says-it-is-cleaning-and-is-not). The tell is
`phase` reading `stale`, and only a power cycle clears it.

## Why does my robot keep stopping?

**Applies to:** Every robot

**Cause:** The robot keeps its own reasons for the last ten runs that ended.  
**Fix:** Read `recent_pause_reasons` and `most_frequent_pause_reason` on the error sensor.

The error sensor carries two attributes the robot itself provides:

- **`recent_pause_reasons`** — the reasons the last ten runs ended, as
  the robot's own codes
- **`most_frequent_pause_reason`** — the commonest of them, named

A robot that has aborted four of its last ten runs for the same reason
is telling you something a single incident does not. There is no
threshold attached: nobody has enough field data yet to say what counts
as a lot, and a warning without one would be a guess.

## A paused mission disappeared on its own

**Applies to:** Every robot

**Cause:** Pausing sets an expiry, 90 minutes on the firmware measured; then the robot drops the mission.  
**Fix:** Resume or dock before the mission expiry sensor runs out. Pausing is not a way to park a robot.

Pausing sets an expiry, and the robot drops the mission when it runs
out. **Ninety minutes** on the firmware this was measured on
(`daredevil 2.6.0`, i3+) — the robot sets `expireTm` to now plus 5400
seconds the moment you pause.

After that the mission is gone, not paused. Resuming does nothing
because there is nothing to resume.

The mission expiry sensor shows the countdown, so a paused robot tells
you how long it will wait. A paused robot also drains at roughly
0.3% battery per minute, which over ninety minutes is most of a
charge — pausing is not a way to park a robot.

Measured by @Young9898 on a dedicated test unit. Other firmwares may
use a different window; the sensor reads the robot's own value rather
than assuming ninety minutes.

## The robot will not drive home on a low battery

**Applies to:** Every robot

**Cause:** Below some charge (about 21 % on the one robot measured) the robot refuses `dock` as well as starts.  
**Fix:** Recall it on low battery before that point, not at it.

Below a certain charge the robot refuses **`dock` as well as mission
starts** — so a robot stranded mid-floor will not accept the one command
you most want it to take. The readiness sensor reads *Insufficient
charge*.

**If you automate a recall on low battery, it has to fire before the
threshold**, not at it.

Where the threshold sits is not known. Every recorded occurrence was at
or below roughly 21% on one i3+ (`daredevil 2.6.0`), but whether that is
a fixed percentage, computed against the distance home, or subject to
hysteresis is unmeasured — and whether `start` and `dock` share the same
gate is unknown too. Treat 21% as the only number anyone has seen rather
than as the boundary.

Observed by @AlakazipLabs across two weeks of lossless shadow logs.

## I sent it to a room on another floor and it got lost

**Applies to:** Robots with several maps

**Cause:** A robot cleans only the map it stands on; elsewhere it searches for landmarks that are not there (Prime: error 69).  
**Fix:** Carry it to that floor first, or use a favorite made for that map in the iRobot app.

Expected, and not something this integration can prevent.

A robot can only be on one floor at a time. Asking it to clean a room on
a map it is not standing on means asking it to find landmarks that are
not there: it drives, searches, fails to place itself, and stops. On
Prime robots that surfaces as a navigation error — @chairstacker saw
about three minutes of wandering, then "Roomba is a little lost" and
**error 69**.

**Why the command is not blocked.** This integration knows which map the
robot last *reported*, and that value is routinely stale. Another tester
ran a favorite for a map we did not consider active and the robot went
straight there — because it was physically on that floor, whatever the
flag said. Refusing on a stale flag would block missions that work.

A mismatch is written to the Home Assistant log when the command is
sent, naming both maps, so an unexplained navigation error a
few minutes later has something to connect it to.

**What actually works across floors:** carry the robot to that floor
first, or use a **favorite** created in the iRobot app for that map.
Favorites carry their own map, which is what makes them the shortest
route to a one-press control for another floor.

**On Prime error numbers.** Prime robots report a different error
namespace from the older Classic ones — the same number means different
things on the two, with no overlap at all across the sixteen codes they
share. Rather than show a Classic label that would be wrong, Roomba+
shows the raw code. `Error 69` is the robot's own number for this.

## The robot emptied its bin and I did not ask it to

**Applies to:** Robots on a Clean Base

**Cause:** A `dock` command to a robot already on a Clean Base empties the bin.  
**Fix:** Check automations that send `vacuum.return_to_base` while the robot is home.

Most likely you sent it home while it was already home.

A `dock` command means two different things depending on where the robot
is. Away from the dock it is a recall. **On the dock it is an
evacuation** — the robot runs its bin-empty cycle and settles back to
idle, about 22 seconds end to end.

That is the robot's own behaviour, not something this integration adds.
It was established by a deliberate test: one `dock` command to a robot
sitting at 100% on its dock, nothing sent before or after, every packet
captured (@AlakazipLabs, i3).

So `vacuum.return_to_base` — the **Return to dock** button, or the
service in an automation — will empty the bin if the robot is already
there. Home Assistant has no separate notion of "go home" versus "empty
now", so pressing it twice gives you two evacuations.

**What this integration deliberately does not do** is suppress the
command when it thinks the robot is docked. Deciding that would mean
trusting the reported activity, and a wrong guess would swallow a real
recall — a robot left stranded mid-floor is a worse outcome than an
unwanted bin empty.

**If your bin empties more often than you expect**, an automation
sending `return_to_base` on a schedule or at the end of a mission is the
first thing to check. Robots with a Clean Base also have their own
`autoevac_frequency` setting, which iRobot's own service has been known
to ignore.

---

[Troubleshooting](../TROUBLESHOOTING.md) · [Documentation home](../README.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
