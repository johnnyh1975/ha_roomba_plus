[Roomba+](../../README.md) › [Documentation](../README.md) › Notifications and blueprints

# Notifications and blueprints

Get told when a mission ends, the robot is stuck or a part is due: with a shipped blueprint, a device trigger or an event. Every event and its fields: [Events](../reference/events.md). Ready-made recipes: [Automations](../AUTOMATIONS.md).

**Applies to:** all robots. A few triggers exist only where their entity does; the [device triggers](../reference/events.md#device-triggers) say which.

## The quickest way: a blueprint

**Applies to:** all robots; *Vacuum then Mop* needs a vacuum and a mop robot, *Demand Clean Alert* demand cleaning

*New in 4.6:* the blueprints come with the integration. Open **Settings → Automations & scenes → Blueprints**, pick one and fill in the robot and your notification action.

![The blueprints page in Home Assistant with the seven Roomba+ blueprints](../images/blueprints.png)

| Blueprint | What it does |
|---|---|
| **Roomba+ Curated Notifications** | Up to five notifications you pick: mission complete, maintenance due, robot stuck, map retrain detected, battery capacity critical ([recipe](../AUTOMATIONS.md#notification-blueprint)) |
| **Roomba+ Exception Notifications** | Nothing after a normal mission; a notification only when something is wrong: an error or stuck end, the same error again and again, stuck in the same place at the same time, unusual missions, scheduled cleans skipped |
| **Roomba+ Maintenance** | A part or care task is due, with the care guide one tap away and buttons on the phone to mark it done or snooze it |
| **Roomba+ Robot Went Silent** | The robot stopped reporting: every entity keeps its last value, so nothing else looks wrong |
| **Roomba+ Demand Clean Alert** | The robot started on its own because the floor was dirtier than usual |
| **Roomba+ Vacuum then Mop** | Starts a Braava when a Roomba finishes |
| **Roomba+ Smart Start on Away** | Starts cleaning when everyone leaves, at once or timed to be done before you are back |

<img src="../images/blueprint-form.png" alt="The Curated Notifications blueprint filled in: the robot, a notification action, and a switch for each of the five notifications" width="640">

What *Mission complete* then sends, here as a notification in Home Assistant:

<img src="../images/notification.png" alt="The notification after a clean: Roomba, mission completed, with the number of rooms and the area in square metres and square feet" width="420">

The blueprints are copied to `blueprints/automation/roomba_plus/` when Home Assistant starts. A file that exists is never overwritten, a blueprint copied once is not copied again (so one you delete stays deleted), and one you imported through its link before is not copied beside it. A newer version of a shipped blueprint does not replace your copy; the release notes say when one changed, and importing it from its link again updates it.

## Without YAML: a device trigger

**Applies to:** all robots; the map retrain triggers on Classic Smart Map robots

In the automation editor, **Add trigger → Device**, pick the robot and one of its triggers: cleaning started, cleaning finished, stuck, bin full, start blocked, docked, error, room completed, maintenance due, health score drop, map retrain started or completed, firmware updated. Only the triggers that can fire on your robot are offered.

## On a dashboard, for every user: event entities

**Applies to:** all robots

`event.<robot>_mission_completed`, `_mission_started`, `_room_completed`, `_stuck`, `_mission_result`, `_maintenance` and `_command` change state when their moment happens, with the details as attributes. Unlike the bus events, which only administrators can subscribe to from the frontend, an entity reaches every user who can see the robot, and works as a *State* trigger in an automation.

## With all the details: an event

**Applies to:** all robots

Every moment is also an event on the bus (`roomba_plus_mission_completed`, `roomba_plus_stuck`, …) with everything Roomba+ knows about it: the rooms, the area, the result, why a mission was unusual. Use an *Event* trigger:

```yaml
triggers:
  - trigger: event
    event_type: roomba_plus_mission_completed
actions:
  - action: notify.mobile_app_phone
    data:
      message: >
        {{ trigger.event.data.name }} finished ({{ trigger.event.data.result }}),
        {{ trigger.event.data.rooms_cleaned }} rooms
```

`entry_id` and `name` say which robot. The fields of every event: [Events](../reference/events.md#event-bus).

## A command that did not arrive

**Applies to:** all robots

A start that the robot never begins is the failure nobody notices. Roomba+ watches every start it sends; if no mission begins within 20 seconds (Classic) or 60 seconds (Prime), it fires `roomba_plus_command_not_delivered`, sends the command once more if the robot is idle, and `event.<robot>_command` changes state. The recipe: [Tell me when a start did not arrive](../AUTOMATIONS.md#tell-me-when-a-start-did-not-arrive-460).

**On Prime**, a renewed login can give the robot a different MQTT topic prefix
than it was built with. The entry then reloads to rebuild the connection, at
most once per robot every 4 hours; a further change within that time is logged
as a warning. The clean is not started again: whether a start being watched
arrived can no longer be told, so the watch ends with `prefix_changed` in the
diagnostics (`command_watches`) and a log line, and nothing is resent. This has
not yet been seen on a robot in the middle of a session.

## Obstacle photos to review

**Applies to:** Classic robots with a camera (j5 to j9, Combo j9+, c7/c9, X0) and an iRobot account in Roomba+ · Configure → *Behavior* → *Fetch the obstacle review* (off by default)

A robot with a camera photographs what it avoided during a mission (shoes, cables, socks) and the iRobot app offers those photos for review for seven days. With the option on, Roomba+ asks the iRobot account for the review of each mission, 2, 15 and 60 minutes after it ends, and stops asking once the photos are there.

`sensor.<robot>_obstacle_review` shows the review's state: *No photos*, *Ready for review*, *Reviewed*, *Expired* (seven days after the photos, without a review) or *Error*. Its attributes are the mission number, how many photos there are, the categories with their counts (`{"shoes": 1}`), when the review expires and when Roomba+ last asked. Nothing that identifies a photo, a place or a phone.

To be told when there is something to review, use a *State* trigger on that sensor with *Ready for review*. The photos themselves and the review stay in the iRobot app: they are encrypted for the phones the app registered, and approving a photo sends iRobot its key.

---

[Documentation home](../README.md) · [Troubleshooting](../TROUBLESHOOTING.md) · [Questions and reports](https://github.com/johnnyh1975/ha_roomba_plus/issues)
