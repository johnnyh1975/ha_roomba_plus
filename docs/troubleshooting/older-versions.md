[Roomba+](../../README.md) › [Documentation](../README.md) › [Troubleshooting](../TROUBLESHOOTING.md) › Older versions

# Older versions

Problems that a version before 4.4 had, kept for anyone still running one.


## HACS shows only `main`, and downloading it hangs

**Applies to:** Every robot · HACS before Home Assistant 2026.11 · fixed by 4.0.0

The log carries a 404:

```
Download failed - Got status code 404 when trying to download
.../releases/download/main/ha_roomba_plus.zip
```

**Fixed by v4.0.0.** Update normally — no beta channel, no manual download.
4.0.0 is a normal release rather than a pre-release, so it is the newest thing
HACS can see and offer, and the fallback that produced the 404 no longer
happens.

**Why `main` used to fail:** with betas off HACS found no eligible release and
offered the default branch instead. It then looked for a release asset on a tag
called `main`, which does not exist — so the download 404'd and the wheel spun
forever. Nothing was wrong with your setup.

**Every v4 release before 4.0.0 was a pre-release**, because the whole v4 line
ran through alphas and betas. With betas off, HACS had nothing in the v4 line
to offer at all.

The rest of this section is kept because the mechanism will recur the next time
a long pre-release series runs — and because it explains why the problem
appeared when it did. (Found by @pk-1966, who worked it out unaided.)

**The mechanism, read from HACS's own source** rather than guessed (the source
of HACS before Home Assistant 2026.11; whether the Marketplace reads releases
the same way has not been checked):
`RepositoryBase.get_releases()` makes ONE call to GitHub's release list and
filters what comes back — it does not paginate. GitHub returns 30 releases per
page by default, so HACS only ever sees the 30 most recent.

By the end of the beta there were **49 v4 pre-releases** on top of v3.5.2. All
thirty HACS saw were pre-releases, every one skipped when betas were off, and
it ended up with an empty list — hence the fallback to the default branch.

This is also why it used to work: the stable release stayed reachable until the
**thirtieth** alpha pushed it out of the window. And it is why publishing 4.0.0
fixes it outright rather than merely improving it — there is a non-pre-release
inside the window again.

**Install v3.5.1 manually:** download the `ha_roomba_plus.zip` asset from the
[v3.5.1 release](https://github.com/johnnyh1975/ha_roomba_plus/releases), unpack
it into `config/custom_components/roomba_plus/`, and restart. HACS will then
show it as installed but will not offer updates for it.

That is a consequence of running a long alpha in the same repository as the
stable line, not something you did wrong.

## Mission progress gets stuck reporting a completed room as still in progress

**Applies to:** i/s series · handled since 2.8.0

On lewis-firmware robots (i7+/s9+), the robot occasionally reports a brief non-cleaning phase between rooms that can confuse the progress sensor. As of v2.8.0, Roomba+ detects these transitions automatically using your robot's real per-room cloud time estimates, so this should self-correct within the next room change. If it doesn't, call `roomba_plus.advance_room` to manually move to the next room — it's a no-op if the robot is actively cleaning or already at the last planned room, so it's safe to call speculatively.

## Rooms from another floor appear in the list

**Applies to:** Robots with several maps · fixed in 4.2.4 and 4.2.5

Fixed in v4.2.4 for rooms and v4.2.5 for zones. Before those, every map
the robot knew was merged into one flat list, so a room from a map the
robot was not on could be selected — and produced the 224 above.

## Mission sensors on Prime robots

**Applies to:** Prime robots · fixed in 4.0.0a41 and a42

**`clean_streak` or `area_cleaned_today` only updates after a reload**

Fixed in 4.0.0a42. Mission records for Prime robots come from the cloud
history sync, and that sync used to run at setup and then every six
hours — so a mission finishing at 07:00 was invisible to these sensors
until the next tick or the next reload.

It now syncs the moment the robot reaches `charge` on the dock. If you
still see a delay after a mission ends, that is worth reporting.

---

**`clean_streak` drops to 0 after midnight**

Also fixed in 4.0.0a42. The count was tied to "today", so an unbroken run
of any length read 0 every night until the day's first mission.

A streak may now end today **or** yesterday: not having cleaned yet today
does not break it, but a whole missed day does.

---

**`clean_streak` shows a decimal like 9.89725**

Fixed in 4.0.0a41 — the sensor was declared as a measurement, so history
graphs interpolated between whole numbers. If you still see decimals,
the old statistics remain in the database; they will age out, or you can
clear them under Developer tools > Statistics.

## Lifetime energy went backwards, or utilisation read above 100%

**Applies to:** Classic robots · fixed in 4.0.0b4

Fixed in v4.0.0b4. Both sensors could violate their own contracts: the
lifetime energy figure is a `total_increasing` statistic, and one that
decreases corrupts long-run history in a way that only shows up months
later as a wrong-looking graph.

Energy now floors at a persisted high-water mark, so a source value that
drops no longer drags the total down with it. Utilisation is capped at
100%.

If your history already contains a dip, the statistic will pick up from
the high-water mark rather than repairing the recorded past — Home
Assistant's own statistics tools can adjust historical values if that
matters to you.

## Total energy consumed shows an unexpected value after upgrading to v2.5 on a Roomba 980

**Applies to:** 900-series · upgrading to 2.5

Expected — v2.5 corrects the energy calculation for 900-series robots. The 980/985 firmware reports a raw BMS value approximately 3.73× the actual mAh; previous versions used this raw value directly. After upgrading, the sensor shows the correct lower value and continues accumulating from that point.

## The coverage heatmap does not line up with the room map

**Applies to:** Classic robots · fixed in 4.0.0a45

Fixed in v4.0.0a45. It was drawn upside down against every other map —
measuring upward from the bottom of the grid while the rest measure
downward from the top. A row of cells at one edge was also always
missing, for a related reason.

If the two still disagree after updating, that is a different problem
and worth reporting: mark two or three known places on both images (the
dock is the easiest) and say where each one landed.

## The per-room sensors did not appear after enabling the option

**Applies to:** Prime robots · fixed in 4.0.0a47

Fixed in v4.0.0a47 for Prime robots, where the option created no
entities at all. If they are still missing after updating, a diagnostics
download will show whether the region names have arrived —
`region_names.merged` lists every room and zone the integration knows.

## Room names are missing on a local-only install

**Applies to:** Classic robots without an account · fixed in 4.0.0b1

Fixed in v4.0.0b1. Zone names you have saved live in the integration's
own options and need no cloud — but they were being discarded when no
cloud credentials were configured.

If you have never configured cloud credentials at all, there is nothing
stored to recover. Region ids can be discovered by sending a room clean
with a candidate id while the robot is docked: a valid id starts a
mission within about ten seconds, an invalid one does nothing at all.
Recall the robot and try the next.

**From the dock only, and re-dock between probes.** This is not a
convenience — off the dock, a region-targeted start does nothing
whatever the id, so a valid id and an invalid one look identical and
the probe reads the entire id space as invalid. Measured across eight
sends in four different states (@Young9898).

That launches real missions and advances the robot's mission and
evacuation counters, so it is a last resort rather than a setup step.

## Something I asked for just did not happen (before v4.1.0)

**Applies to:** Every robot · fixed in 4.1.0

Four separate faults shared one symptom: nothing happened, and no error
appeared anywhere. A rejected command and a robot that was already where
you wanted it look identical from Home Assistant.

All four are fixed in v4.1.0. If you saw any of these on an earlier
version, that is what it was:

**A schedule created from the calendar never appeared in the iRobot
app** — on i7, i8, s9, j7 or any other i/s/j robot. The calendar wrote
the wrong shape under the right key and the robot discarded it. Reading
always worked, so the calendar itself looked correct.

**A zone clean went to the wrong place, or nowhere.** `clean_zone` sent
zones as if they were rooms. Region ids are numbered per map, so the
wrong type usually names a real but different region — the robot did
something, just not what you asked.

**The clean-zone button cleaned the wrong room.** If your selection was
on a map the robot had not run on most recently, the button discarded it
and repeated whatever ran last.

**`clean_room` answered "unknown room" for a room that exists.** Only
rooms on the most recently used map could be named. Households that keep
a small secondary map — a bathroom-only map for spot cleaning, say —
lost access to every room on their main map after using it.

None of these needs any action beyond updating. If you built an
automation around one of them, though, it is worth re-checking: an
automation written to work around a bug can break when the bug does not.

## "Robot MQTT connection lost during mission" fires right after starting a mission

**Applies to:** Classic robots · fixed in 2.9.0

Fixed in v2.9.0. A genuine, benign Wi-Fi gap of a few minutes right after undocking (the robot reassociating with your router while it physically moves away) was previously misreported as a sustained connectivity problem — this affected any robot, but was more common on older robots with weaker Wi-Fi hardware or an aftermarket battery. The watchdog now waits at least 7 minutes after a mission starts before it can fire at all, regardless of silence duration; a genuine outage later in the mission is still caught normally. If you still see this fire within the first 7 minutes of a mission on v2.9.0 or later, that's unexpected — please open an issue with the last known phase and silence duration shown in the message.

---

[Troubleshooting](../TROUBLESHOOTING.md) · [Documentation home](../README.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
