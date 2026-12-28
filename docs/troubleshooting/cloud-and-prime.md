[Roomba+](../../README.md) › [Documentation](../README.md) › [Troubleshooting](../TROUBLESHOOTING.md) › iRobot account, cloud and Prime robots

# iRobot account, cloud and Prime robots

Signing in, the cloud data, and what is particular to Prime robots.

## Cloud authentication fails

**Applies to:** Every robot with an iRobot account

**Cause:** The message says which: a rejected login, a locked account, too many sessions, a certificate problem, or iRobot's cloud.  
**Fix:** Follow the line for your message below; with a locked account, wait rather than retry.

The message says which of these it is, in your language:

- **The login was rejected:** check the email address and password of your iRobot account.
- **The account is temporarily locked:** do *not* re-enter your password. The lock clears by itself, usually within minutes, and every new attempt can extend it. A Classic robot goes on without the account, and Roomba+ asks it again after an hour. For a Prime robot, disable the Roomba+ entries of that account, wait about ten minutes, then enable them again.
- **Too many active sessions:** close the iRobot app on all devices and wait a few minutes before retrying.
- **Home Assistant cannot check iRobot's certificate:** the certificate store of the system Home Assistant runs on is missing or out of date. Waiting does not fix this one; updating the system's CA certificates does.
- **iRobot's certificate has expired**, or **iRobot's cloud has a problem of its own:** on iRobot's side, usually fixed within hours.

All robots on one iRobot account share one cloud login, so a failed login is tried once for all of them, not once per robot.

**After changing the iRobot password**, every robot of the account asks for the new one. Enter it for any one of them: the others that had the same old password take the new one and restart by themselves.

## iRobot's cloud is down, or the account is rejected

**Applies to:** Classic robots with the iRobot account

**Cause:** iRobot's cloud cannot be reached, or no longer takes the login.  
**Fix:** Nothing for the robot: it keeps running over the local connection, also after a restart. For a rejected login, enter it again where Home Assistant asks for it.

Roomba+ keeps the account's rooms, zones and maps as it last read them and
starts with them when the cloud does not answer: room cleans, room names,
favorites and the rooms map stay. `rooms_read_at` on the rooms map and
`read_at` of [`get_rooms`](../guides/scripts-and-assist.md) say how old they are. What only the cloud has,
such as new missions in the history, waits until it is back; Roomba+ tries
again after ten minutes, after an hour while the account is locked, later once
a day and after each mission.

A robot set up for the first time while the cloud is down has nothing stored
yet, and gets its rooms with the first successful read.

## The iRobot account lists no robots

**Applies to:** Every robot with an iRobot account

**Cause:** The robot is on another account, or you signed in with a different one.  
**Fix:** Follow the line for your message below.

The login works, but the setup ends without a robot to pick. The message
says which case it is:

- **The robot is registered to another iRobot account.** Usual with a
  second-hand robot that the previous owner never removed. Remove it from
  that account in the iRobot app (or ask the previous owner to), add it
  to your own account, and run the setup again. Do not retry the setup
  over and over in the meantime: every attempt is a login, and nothing
  changes until the robot is moved.
- **The account returned no robots.** Check that you signed in with the
  account the robot was added to in the iRobot app. The country is an
  unlikely cause: every country checked so far reaches the same iRobot
  servers.
- **The cloud lists robots the login did not return.** Not seen on a
  real account yet. Please open an issue with a debug log of the setup
  attempt; it contains only counts, no robot ids.

"Every robot is already configured" means exactly that: each robot of
the account already has its entry here.

## Cloud mission history not available for my Roomba 980

**Applies to:** 900-series with an iRobot account

**Cause:** The cloud history was not fetched.  
**Fix:** Open Configure → *iRobot cloud credentials*, save it again, then restart Home Assistant.

Go to Settings → Roomba+ → Configure → iRobot cloud credentials, re-save your credentials, then restart HA.

## No favorite buttons

**Applies to:** Prime robots

**Cause:** Prime favorite buttons are off by default, or none reached the integration.  
**Fix:** Configure → Behavior → *Create a button for each saved favorite*; the diagnostics' `favourites` block says which reason applies.

Favorites from the iRobot app appear as one button each on Prime robots when *Create a button for each saved favorite* is on (Configure → Behavior). If they are missing,
**download diagnostics** — the `favourites` block reports how many reached the integration and
whether the buttons are switched on, which tells apart the two reasons they could be absent.

A count of zero on an account that has favorites is worth reporting.

## A Prime robot that says it is cleaning and is not

**Applies to:** Prime robots

**Cause:** A mission that ended in an error left the robot's cloud document at `run`; every command is accepted and ignored.  
**Fix:** Power-cycle the robot. `phase` reading `stale` is the sign.

**Symptoms.** The vacuum shows `cleaning` for hours or days. Scheduled missions stop running and
nothing reports an error. Commands from Home Assistant — start, stop, dock, find — are accepted and
have no effect. The iRobot app shows the same phantom mission and its End Job button does not clear
it.

**What is happening.** A mission that ends in an error can leave the robot's cloud document stuck at
`{phase: "run"}` with no terminal state ever written. The robot is fine and still talking — it keeps
reporting its battery — but every consumer reading that document, including iRobot's own app, sees a
mission that never ended.

Observed on a Roomba Combo (Y351020) for **61 hours** after an error 48 mission, during which two
daily schedules were skipped silently and every remote command was swallowed.

**How to recognise it.** Roomba+ reports `phase` as **`stale`** when the robot's battery is rising
while the document claims it is running, and has been running for more than ten minutes — charging and cleaning are mutually exclusive, and the
robot supplies both numbers. `readiness` will read `NONE` throughout: the sensor whose job is "why
won't it start" has no answer, because the robot claims nothing is blocking.

**Why this matters beyond the display.** In this state the robot ignores commands from everywhere —
Home Assistant, the app, an automation — while accepting every one of them. A `vacuum.start` that
does nothing is not a broken integration; it is a robot whose cloud document has stopped tracking
it. If `phase` reads `stale`, that is the explanation, and the fix below is the whole of it.

**What does not fix it:**

- `vacuum.stop` from Home Assistant — delivered, no effect
- End Job in the iRobot app — no write is even attempted
- Running a mission with the physical button — a locally started mission appears nowhere in this
  document, before, during or after
- Docking at the end of that mission

**What does fix it: power cycle the robot.** Hold the power button until the light ring goes dark,
then wake it. On reconnect it re-reports its true state, and the cloud finalises the stuck record —
in the observed case closing a 61-hour phantom as `ok` at a timestamp matching the reboot to the
minute.

Nothing softer reaches it, and no integration can do this for you.

**Why ten minutes.** A robot that recharges mid-mission and resumes enters `run` while its battery
is still climbing from the charge — genuinely running and genuinely rising, the one case where this
test would lie. The freeze rises for hours, so the delay costs nothing; without it, an automation
watching for `stale` would be woken by a healthy robot finishing a recharge.

**The error text is on the error sensor.** `error_title` and `error_description` carry iRobot's own
wording as attributes, so an automation can say what went wrong rather than quoting a number;
`error_action` says what to do where the text is ours (the battery errors, and errors whose app
text only points to its guide); `help_url` links iRobot's article for the error. Error
48 reads "An obstacle blocked the entrance to a room" — on one tester's robot that single code
accounted for 93 of 111 timeline errors and every incomplete mission in the archive.

## Mission history export

**Applies to:** Every robot

**Cause:** Moving the history to another installation, or keeping a copy.  
**Fix:** Use the export below; `create_backup` saves everything Roomba+ stores for the robot.

```bash
curl -H "Authorization: Bearer <token>" \
     "https://<ha>/api/roomba_plus/<entry_id>/mission_history?format=export" \
     -o roomba_backup.json
```

## Mission history import

**Applies to:** Every robot

**Cause:** Bringing an exported history back.  
**Fix:** Post it as below; it is safe to repeat.

```bash
curl -X POST \
     -H "Authorization: Bearer <token>" \
     -H "Content-Type: application/json" \
     -d @roomba_backup.json \
     "https://<ha>/api/roomba_plus/<entry_id>/mission_history/import"
```

Import deduplicates by `id` — safe to run multiple times. Returns `{"imported": N, "skipped": N, "errors": []}`.

The `entry_id` is found in Settings → Devices → Roomba+ → ⋮ → System information.

---

[Troubleshooting](../TROUBLESHOOTING.md) · [Documentation home](../README.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
