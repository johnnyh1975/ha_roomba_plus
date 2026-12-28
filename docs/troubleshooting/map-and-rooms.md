[Roomba+](../../README.md) › [Documentation](../README.md) › [Troubleshooting](../TROUBLESHOOTING.md) › Map and rooms

# Map and rooms

The live map, room detection, room names, and cleaning by room or area.

## No map entities on a Smart Map robot

**Applies to:** Smart Map robots (i, s, j series)

**Cause:** The robot reports no saved map, or *Enable live map* is off under Configure → Map.  
**Fix:** Save the map in the iRobot app and wait until Roomba+ has reloaded, then add the iRobot account under Configure → *iRobot cloud credentials*.

An i3 without a saved map gets no map images, and Configure does not offer the iRobot account; a notice under Settings → System → Repairs says so. Once the robot reports its first map, Roomba+ reloads by itself after the robot has been on its dock for 15 minutes without a mission, once per start of Home Assistant. To have it at once: Settings → Devices & services → Roomba+ → ⋮ → *Reload*.

With a saved map but without the account, *Room map* and *Coverage heatmap* exist and can stay empty: their floor plan comes from iRobot's cloud, which the robot has to be able to reach. An i3, i4 or i5 on `daredevil` firmware has no live path either way: [Robots that do not report their position](../guides/dashboards-and-maps.md#robots-that-do-not-report-their-position).

## Smart Map zones not appearing (i/s/j-series)

**Applies to:** Smart Map robots (i, s, j series)

**Cause:** Without the iRobot account, zones come from positions the robot sends, and many Smart Map robots send none.  
**Fix:** Add the iRobot account: the names come from the cloud. The diagnostics' `position` says whether the robot sends positions: `null` when it sends none, a note that it is withheld when it does (the coordinates themselves only with debug logging on).

Check the diagnostics download's `"position"`, **not** `"cap": {"pose": ...}`.

`cap.pose` is a compile-time constant on lewis firmware — it says
nothing about whether a robot publishes a position. Four robots across
three firmware families report `pose: 2` and have never sent one; a
900-series reports `pose: 1` and sends them continuously. The split
looks like cause and is a correlation with model generation. If cloud credentials are configured, zone names come directly from the cloud and the naming repair flow is suppressed.

## Rooms have no names although an account is linked

**Applies to:** Smart Map robots with the iRobot account, Classic

**Cause:** The room has no name in the iRobot app, or the linked account holds no map of this robot.  
**Fix:** Name the room in the app or under Configure → *Rooms & zones* → *Name rooms and zones*; for a missing map, check that it is the account the robot is registered with.

A notice under Settings → System → Repairs says which of the two it is, and
lists the rooms by their number. *Name rooms and zones* shows the map with
the same numbers. The notice goes once every room on the map has a name; a
name given in the app arrives with the next daily read, or after a reload.

## Zone management — changes not reflected in dropdown immediately

**Applies to:** Classic robots

**Cause:** The select refreshes with the robot's next message.  
**Fix:** Wait a few seconds while the robot is active.

Alias and hidden changes are written immediately, but the zone select dropdown may take one MQTT message cycle to refresh. Typically resolves within seconds when the robot is active.

## `clean_room` says "rooms from different maps" after deleting the old map

**Applies to:** Smart Map robots with an iRobot account

**Cause:** The iRobot cloud still reports the deleted map, for up to 24 hours.  
**Fix:** Save the cloud credentials step under Configure again to refresh at once.

The iRobot cloud cache may take up to 24 hours to clear. Re-save the cloud credentials step in Configure to force an immediate coordinator refresh.

## `clean_room` or `vacuum.clean_area` raises `no_valid_segments` immediately after setup

**Applies to:** Smart Map robots with an iRobot account, Prime robots

**Cause:** The first cloud fetch has not finished, so no rooms are known yet.  
**Fix:** Wait a few minutes and retry. If it stays, check `region_count_active` in the diagnostics.

The active pmap ID may not yet be available — typically happens on fresh install or immediately after adding cloud credentials before the first cloud fetch completes. Wait a few minutes and retry. If it persists, check that `region_count_active` in diagnostics is > 0.

## "Map vacuum segments to areas" repair fires — what do I do?

**Applies to:** Smart Map and Prime robots · Home Assistant 2026.3 and later

**Cause:** Home Assistant asks once which room belongs to which area, for `vacuum.clean_area`.  
**Fix:** Map the rooms (vacuum entity → ⚙ → *Map vacuum segments to areas*), or dismiss it if you use `clean_room` only.

This is a one-time HA setup step for `vacuum.clean_area` (HA 2026.3+). Open the vacuum entity → ⚙ Entity settings → "Map vacuum segments to areas", match each robot room to a Home Assistant area, and save. Full instructions: [Clean by Home Assistant area](../guides/clean-rooms.md#clean-by-home-assistant-area).

If you don't use `vacuum.clean_area`, dismiss the repair — `roomba_plus.clean_room` works without it.

## "Map vacuum segments to areas" dialog shows no rooms on the left

**Applies to:** Smart Map and Prime robots · Home Assistant 2026.3 and later

**Cause:** Roomba+ has no rooms to offer yet: no account, no Smart Map, no saved map, or the first fetch is not done.  
**Fix:** Work through the list below.

The left column is populated from the iRobot cloud, so an empty list means the integration has no room data to offer yet. Check, in order:

- **Cloud credentials configured?** Room segments require the cloud coordinator (Settings → Configure → iRobot cloud credentials). Local-only setups have no room names to map.
- **SMART robot?** Only i/s/j-series robots expose cloud rooms. 900-series (EPHEMERAL) robots have no cloud pmap, so they list no segments here and don't support room- or area-targeted cleaning at all (`clean_room` and `vacuum.clean_area` are SMART-only) — they clean the whole floor.
- **Map finalized in the iRobot app?** If rooms aren't named/saved in the iRobot app, the cloud returns none. Open the app, confirm the room layout, then re-save the cloud credentials step in Configure to force a coordinator refresh.
- **First fetch completed?** On a fresh install, wait a few minutes for the first cloud poll, then reopen the dialog. Check `region_count_active` in the diagnostics download is > 0.

## The live map does not match the room

**Applies to:** 900-series and Smart Map robots

**Cause:** The path breaks where the robot's position jumped (a relocalisation or a pickup), and a stretch it cannot place is left out of the stored map.  
**Fix:** Nothing to fix. Frequent gaps during ordinary cleaning are worth reporting.

Two things are deliberate.

**Gaps in the trail.** The path now breaks where the robot's reported
position jumped further than it could have driven: a relocalisation, or
someone picking it up. A line drawn straight through would assert travel
that did not happen. A gap is the honest picture
of "the robot was here, then it was there, and nothing connects them".

Frequent gaps during ordinary cleaning are worth reporting: the
threshold measures itself from the robot's own message rate, so it
should only trigger on genuine discontinuities.

**Coverage after a pickup may be missing.** If the robot is moved
mid-mission, the stretch before the move sits in an unknown position.
Roomba+ tries to place it by matching its coverage pattern against area
it already knows, and leaves it out of the stored map when the match is
not clear. It still appears in the live view for that mission. Losing a
stretch costs coverage the next mission re-drives; storing it at the
wrong offset would corrupt the map permanently.

## Rooms are wrong, or fewer than expected

**Applies to:** 900-series

**Cause:** Areas come after three missions and follow coverage, not walls; an uncrossed doorway reads as a wall.  
**Fix:** Let it run more missions through the doorways; give two areas the same name to make one room (Zone management).

**Rooms need three completed missions.** Nothing appears before that,
and this is on purpose — see [Room detection](../explanations/how-rooms-are-found.md)
for why an early map produces rooms that later disappear.

**The shape follows coverage, not walls.** Room outlines are built from
where the robot drove, so furniture leaves holes and edges fall short of
the wall by roughly the robot's radius. Boundaries land at narrow points
in the coverage, which usually but not always means a doorway. More
missions improve the count; they do not change the shape.

If a room is split that should be one, check whether the doorway between
them has actually been driven through — an uncrossed threshold reads as
a wall. Merging is available in the Options Flow.

## `cleaned_rooms` is empty on a mission that definitely cleaned rooms

**Applies to:** Robots with an iRobot account

**Cause:** The cloud's account of the mission has not arrived yet.  
**Fix:** Wait a few minutes after docking. Consistently empty for one robot: report it with a diagnostics download.

That field is built from the cloud's own account of the mission
(`timeline.finEvents`). Empty means **the cloud data has not arrived**,
not that no rooms were cleaned — the two look identical from outside.

Enrichment usually lands within a few minutes of docking. If it is
consistently absent for one robot while another on the same account gets
it, that is worth reporting with a diagnostics download: it now records
whether each stored mission carries a timeline at all.

## Room names show as boxes on the map

**Applies to:** Every robot with a map

**Cause:** The map font has no Japanese, Chinese or Korean characters, and Roomba+ ships none.  
**Fix:** Put a font with your script into `roomba_plus/fonts` in the configuration folder and restart.

The maps draw their labels with DejaVu Sans, which has no Japanese,
Chinese or Korean characters; Roomba+ does not ship a font for them,
which would add 5 to 20 MB to every installation. A label falls back to
the first font that has all its characters:

1. Download a font with your script, for example **Noto Sans JP**,
   **Noto Sans SC/TC** or **Noto Sans KR** (free, SIL Open Font License),
   as a `.ttf`, `.otf` or `.ttc` file.
2. Put it into the folder `roomba_plus/fonts` in your Home Assistant
   configuration folder (the one with `configuration.yaml`; create the
   folder), for example `/config/roomba_plus/fonts/NotoSansJP-Regular.ttf`.
3. Restart Home Assistant.

The folder is outside the integration, so an update keeps the font.
Fonts the system already has (Noto CJK, WenQuanYi, IPA, Nanum) are used
too; Home Assistant OS has none. Until a font is there, the log says once
which characters it cannot draw. The diagnostics download lists the fonts
it found under `map_fallback_fonts` (file names only).

---

[Troubleshooting](../TROUBLESHOOTING.md) · [Documentation home](../README.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
