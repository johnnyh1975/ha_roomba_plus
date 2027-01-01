[Roomba+](../../README.md) › [Documentation](../README.md) › [Troubleshooting](../TROUBLESHOOTING.md) › Setup & connection

# Setup & connection

Adding a robot, its local connection, and moving a robot.

## "Failed to connect" during setup

**Applies to:** Classic robots

**Cause:** Something else holds the robot's one local connection, most often the built-in Roomba integration; or the robot answers the pairing only while it runs.  
**Fix:** Disable the robot in the built-in Roomba integration (or stop rest980, next entry) and close the iRobot app on every phone, then retry; or press **Clean** on the robot and retry at once; or set up with the iRobot account.

A Classic robot takes one local connection at a time. From Home Assistant 2026.11 the built-in Roomba integration loads next to Roomba+, so a robot it is connected to refuses Roomba+. The setup dialog says so when the built-in integration has the same robot. Disable the robot's entry there (⋮ → **Disable**), add it in Roomba+, and leave the built-in entry disabled or delete it: with both running, the two take the connection from each other ([A robot set up in two integrations](installing.md#a-robot-set-up-in-two-integrations-home-assistant-202611-and-later)). A robot on a separate network is not the cause when the built-in integration reaches it: both connect the same way.

A robot that is slow to report gets time: setup waits up to 40 seconds
for the robot's name, and a 980 can take more than 20. A robot that has
reported its state by then but not its name is added as *Roomba*; rename
the entry afterwards. One that has reported nothing fails as above.

**"Connection refused" in the log** means that the robot is there but does not take the connection. The iRobot app can be the one that holds it: while a phone is on the same network, close the app completely on every phone, not only in the foreground. If the robot still refuses, restart it and try again before you open the app.

After a failed try, wait about ten seconds before the next: the attempt the dialog gave up on holds the connection until it ends, and Roomba+ closes it then.

Press the physical **Clean** button on the robot to start a manual cleaning job, then immediately retry credential retrieval in HA. Some models only respond while actively running.

If automatic pairing fails entirely: → [Retrieve iRobot credentials manually](https://www.home-assistant.io/integrations/roomba/#retrieving-your-credentials)

## Setup fails and a rest980 server is still running

**Applies to:** Classic robots

**Cause:** The robot takes one local connection at a time, and the rest980 server holds it.  
**Fix:** Restart Home Assistant once with Roomba+ installed and the server still running (for the room import), then stop the rest980 container and set Roomba+ up.

The robot accepts **one local connection at a time**, and the rest980
server holds it on port 8883 for as long as its container runs. Roomba+
then cannot connect at all, and the setup error says nothing about why.

**Stop the rest980 container before setting Roomba+ up.** The
roomba_rest980 *integration* can stay installed — that is what the room
import reads from, and it is a different thing from the server.

**But restart after installing Roomba+ first, while the container is still running.**
roomba_rest980 builds its room entities during setup from data it fetches
off the server; with the container stopped its config entry fails to load
and those entities never appear, so there is nothing left to import from.
Existing entities are safe — the room data sits on the entity and survives
the server going away. It is only the next start that cannot recreate them.
See [Moving to Roomba+](../MIGRATING.md#from-roomba_rest980).

This is the same constraint behind the entry below and behind "mqtt
slot" errors: **one slot, and whoever holds it wins.** A robot that
refuses a connection is usually not broken; something else is already
connected to it.

## The robot's lights stay on in the dock

**Applies to:** Classic robots

**Cause:** Some robots, such as the 600 and e series, do not sleep while something is connected to them, and Roomba+ keeps its connection open.  
**Fix:** Turn on Configure → Behavior → *Let the robot sleep in its dock*.

Roomba+ then disconnects once the robot rests in its dock, and looks at it every five minutes. It stays connected during a cleaning, for ten minutes after it, for five minutes after a command, and around a cleaning of the robot's own schedule. So give the robot some minutes before you judge its lights.

What changes: a start with the robot's button or the iRobot app shows up to five minutes later, and a command from Home Assistant takes some seconds longer. If the lights still stay on, something else is connected: the built-in Roomba integration, a rest980 server or the iRobot app on your network.

## The robot rejects its password

**Applies to:** Classic robots

**Cause:** The robot has a new password: it was reset, or added to an iRobot account again.  
**Fix:** With the iRobot account linked, nothing: Roomba+ takes the new password from there. Otherwise open the entry → **Reconfigure** and enter the new one.

With the account linked, Roomba+ asks it for the robot's password after a
refusal, at most once an hour, and once a day after the account itself
rejected the login, so that the account does not get locked. Without the
account, or when the account holds the same old password, the entry stays in
"Failed setup, will retry" and names the reason.

**Reconfigure** takes the password from the linked account when you leave the
field empty, or the one the robot gives while its HOME button is held.

## The iRobot app loses connection when Roomba+ is running

**Applies to:** Classic robots

**Cause:** The robot allows one local connection, and Roomba+ holds it.  
**Fix:** Nothing to fix: the app uses the cloud meanwhile. To free the connection for something else, disable or reload the Roomba+ entry.

Expected — the robot only allows one local MQTT connection, and Roomba+ holds it. The iRobot app uses the cloud path meanwhile, which works normally.

To hand the connection to something else, a rest980 container during a migration say, disable or reload the Roomba+ entry.

## A Classic robot was set up cloud-only

**Applies to:** Classic robots set up from an iRobot account

**Cause:** Its model was not known as Classic when it was added from the account, so it took the Prime path.  
**Fix:** Open the entry → **Reconfigure**, enter the robot's IP address and leave the password empty. Remove the unavailable cloud-only entities afterwards.

A Combo j7+ or j9+ added from the iRobot account before 4.4.4 was set up
as a cloud-only robot. To move one that already exists: open its entry, choose **Reconfigure**, enter
the robot's IP address and leave the password empty. Roomba+ takes the
password from your iRobot account, checks the local connection and
switches the entry to it. The entry, its options and its account stay.
The entities of the cloud-only setup stay behind as unavailable; remove
them from the device page.

The same works for any Classic robot that ended up cloud-only. A Prime
robot has no local connection, so for it the check fails and nothing
changes.

## Setup cannot find the robot password

**Applies to:** Classic robots

**Cause:** The robot did not hand out its password on the local network.  
**Fix:** Choose **Set up with my iRobot account**: the password comes from the account, for any model.

Choose **"Set up with my iRobot account"**. It is required for
Prime robots, which have no local setup, and it is also the right
choice for any robot whose password could not be retrieved
automatically, whatever its model.

A robot found on your network needs no password at all when
another robot of the same iRobot account is already running here: the
password comes from the account.

## Replacing or selling your robot

**Applies to:** Every robot

**Cause:** The entry, its history and what Roomba+ learned belong to the old robot.  
**Fix:** Back up, then delete the entry: [Replacing or selling a robot](../MIGRATING.md#replacing-or-selling-a-robot).

Back up first, then delete the entry; the steps, and how to carry the mission history over to
a new robot, are in [Moving to Roomba+ → Replacing or selling a robot](../MIGRATING.md#replacing-or-selling-a-robot).

---

[Troubleshooting](../TROUBLESHOOTING.md) · [Documentation home](../README.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
