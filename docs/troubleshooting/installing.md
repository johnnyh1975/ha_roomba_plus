[Roomba+](../../README.md) › [Documentation](../README.md) › [Troubleshooting](../TROUBLESHOOTING.md) › Installing

# Installing

Installing and updating Roomba+ from the Marketplace or HACS, and the built-in Roomba integration.

From Home Assistant 2026.11, Roomba+ is installed and updated from the
**Marketplace** (Settings → Marketplace), which is HACS built into Home
Assistant. On older versions it is HACS. The catalog, the releases and
Roomba+'s `hacs.json` are the same for both.

## The Marketplace does not offer the new release yet

**Applies to:** Every robot

**Cause:** The Marketplace reads its catalog every 6 hours, and the catalog is rebuilt every 4, so a release can take most of a day to appear.  
**Fix:** Wait. For a beta, switch on **Include pre-releases** in the menu of the Roomba+ page.

The Marketplace reads its catalog every 6 hours, and the catalog itself is
rebuilt every 4 hours, so a release can take most of a day to appear. A
pre-release appears only if you switched on **Include pre-releases** in the
menu of the Roomba+ page, and only while it is newer than the latest stable
release.

## The Marketplace says `hacs.json` is missing

**Applies to:** Every robot

**Cause:** Not the file: it is in the repository root and every release carries the zip it names. Something underneath failed.  
**Fix:** Open an issue with the log lines around the message (Settings → System → Logs).

It is not: `hacs.json` is in the root of the repository, and every release
carries the `ha_roomba_plus.zip` it names. If you see this, open an issue with
the lines from your log around the message (Settings → System → Logs), so the
error underneath can be found.

## Adding Roomba+ fails with `cannot import name 'RoombaClient' from 'roombapy'`

**Applies to:** Classic robots · Home Assistant 2026.10 and earlier

**Cause:** Home Assistant's built-in Roomba integration loaded `roombapy` 1.9.1 first; Roomba+ needs 2.x, and Python keeps the first copy until the next restart.  
**Fix:** Update to Home Assistant 2026.11, or use the workaround in the next entry, restart, then add Roomba+.

The setup dialog stops with "Roomba+ needs the asynchronous `roombapy`
2.x", and restarting does not help, even after deleting the built-in
Roomba integration's entry (@gdenas).

**Why.** This is the other side of the conflict in the next section.
Home Assistant 2026.10 and earlier ship the built-in Roomba integration
with `roombapy` 1.9.1; Roomba+ needs 2.0.2. Python loads one copy of a
library per run, and the integration that loads it first keeps it until
the next restart.

When Home Assistant finds your robot on the network, it prepares the
built-in integration's setup dialog shortly after every restart, whether
or not that integration has an entry. Preparing it installs 1.9.1 and
loads it. Home Assistant logs installs only at info level, so the
default log shows nothing. When you then add Roomba+, Home Assistant
installs 2.0.2 again, but the old copy is already loaded and Roomba+
cannot import what it needs.

Once Roomba+ is set up the order reverses: configured integrations load
before discovery runs, so Roomba+ gets 2.0.2 and the built-in setup
dialog is the one that fails (next section). The two installs still
swap the library on disk at every restart.

**What to do.** Use the workaround in the next section ("A workaround,
if you do not use the built-in integration"), restart, then add
Roomba+.

**Home Assistant 2026.11** moves the built-in integration to `roombapy`
2.0.2, the version Roomba+ requires (checked on 2026.11.0). Both
integrations ask for the same library and neither replaces the other's,
so this no longer happens. After updating, the workaround folder can be
deleted. If the same robot is then set up in both integrations, see
[A robot set up in two integrations](#a-robot-set-up-in-two-integrations-home-assistant-202611-and-later).

If this error appears on 2026.11 or later all the same, the old library
comes from somewhere else: look in `custom_components` for an integration
that requires an older `roombapy`.

## `Error occurred loading flow for integration roomba` in your log, or a Roomba card you cannot dismiss

**Applies to:** Classic robots · Home Assistant 2026.10 and earlier

**Cause:** On Home Assistant 2026.10 and earlier the built-in Roomba integration cannot load next to Roomba+'s `roombapy` 2.x; discovery keeps trying.  
**Fix:** Nothing is broken. Leave it, silence the log, or remove the card with the workaround below. Home Assistant 2026.11 ends it.

Two symptoms of the same cause. In the log:

repeating every few minutes, alongside a blocking-call warning about
`homeassistant.components.roomba.config_flow`:

```
ERROR [homeassistant.components.roomba] Error occurred loading flow for
integration roomba: cannot import name 'Roomba' from 'roombapy'
```

**Home Assistant 2026.10 and earlier.** From 2026.11 the built-in
integration uses the same library as Roomba+, and neither symptom
appears there.

**Nothing is broken.** Roomba+ needs `roombapy` 2.x, which is
asynchronous; Home Assistant's built-in Roomba integration uses the
synchronous 1.x interface. Home Assistant installs one copy of the
library, so the built-in integration cannot import what it expects.

You see this even without that integration set up: Home Assistant finds
your robot on the network and tries to prepare the built-in setup
dialog, which is what fails. Your robot, and Roomba+, are unaffected.

In Settings → Devices & Services, a **Discovered** card for the
built-in Roomba integration keeps coming back. Opening it fails with:

```
Config flow could not be loaded: {"message":"Invalid handler specified"}
```

**Ignoring the card fails the same way (@FJSoninC).** Home Assistant
ignores a discovered device by starting the built-in integration's own
setup flow in "ignore" mode, and that flow is exactly what cannot be
loaded. So the card cannot be dismissed from the UI. The workaround
below is the only way to make it go away.

**What you can do, none of it required:**

*Leave it.* The card and the log line are cosmetic.

*Silence the log messages.* In `configuration.yaml`:

```yaml
logger:
  logs:
    homeassistant.components.roomba: fatal
```

This affects only the built-in integration's own logging. Nothing from
Roomba+ is hidden by it. The card stays.

*Remove the card:* only with the workaround below. With it in place the
built-in setup flow loads again (as an empty one), so the card can be
ignored, or no longer appears at all. An ignored entry does not trigger
the "Two Roomba integrations" notice.

**Why it is not simply fixed:** resolving it means the built-in
integration moving from the synchronous library to the asynchronous
one — a rewrite of that integration, not a version bump, and not ours
to make. Home Assistant made it in 2026.11.

### A workaround, if you do not use the built-in integration

Contributed by @nareso, and it works for a reason worth understanding:
Home Assistant loads an integration from `custom_components/` in
preference to its own copy of the same domain. A folder named `roomba`
containing a manifest with **no `requirements`** therefore shadows the
built-in one, and nothing installs the old library.

`/config/custom_components/roomba/manifest.json`:

```json
{
  "domain": "roomba",
  "name": "Roomba Override",
  "version": "1.0.0",
  "integration_type": "device"
}
```

`/config/custom_components/roomba/config_flow.py`:

```python
from homeassistant import config_entries

class ConfigFlow(config_entries.ConfigFlow, domain="roomba"):
    """Dummy config flow for the overridden Roomba integration."""

    async def async_step_user(self, user_input=None):
        return self.async_abort(reason="not_supported")
```

Restart Home Assistant afterwards.

**Read this part before you do it.** You are replacing a core
integration with an empty one:

- The built-in Roomba integration becomes unavailable. If you have
  entities from it, they stop working. Only do this if you use Roomba+
  for every robot.
- Home Assistant will log that you are running a custom integration it
  has not tested. That warning is correct and expected here.
- It is yours to maintain. Delete the folder to undo it, and check it
  still behaves after Home Assistant upgrades.
- Roomba+ neither ships nor requires this. Deleting the built-in
  integration's entry through Settings stops it running, but not its
  discovery. This is for people who would rather not have it reappear
  through discovery, or who cannot add Roomba+ because of it (previous
  section).

## A robot set up in two integrations (Home Assistant 2026.11 and later)

**Applies to:** Classic robots · Home Assistant 2026.11 and later

**Cause:** From 2026.11 the built-in integration loads next to Roomba+, and both take the robot's one local connection from each other.  
**Fix:** Remove the robot from one of the two.

Roomba+ shows this notice when a robot it runs is also set up in Home
Assistant's built-in Roomba integration.

**Why it is new.** Until 2026.10 the built-in integration could not load
next to Roomba+ (the two sections above), so an old entry of it sat there
and did nothing. From 2026.11 both use the same `roombapy` and both load,
so both connect to the robot. A robot takes one local connection at a
time, and the two take it from each other.

**What to do.** Remove the robot from one of the two. Removing the
built-in integration's entry changes nothing in Roomba+. A different
robot in each integration is fine, and gets no notice.

---

[Troubleshooting](../TROUBLESHOOTING.md) · [Documentation home](../README.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
