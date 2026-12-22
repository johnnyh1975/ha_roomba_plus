# Security

## Reporting a vulnerability

Please report a security issue **privately**, not in a public issue:
[Report a vulnerability](https://github.com/johnnyh1975/ha_roomba_plus/security/advisories/new)
on the repository's *Security* tab.

You get an answer within 7 days. The fix is prepared in the advisory's
private fork, released, and the advisory is published after the release,
with credit to you unless you prefer otherwise.

Only the **latest release** gets security fixes, the latest beta as well
while one is current. There are no backports to older lines.

## What counts

A flaw in Roomba+ itself, for example:

- a password, token, robot password, address or map coordinates that
  reach a log, the diagnostics, an entity attribute or an event;
- data sent anywhere other than the robot on your network or the iRobot
  servers the app uses;
- a way for another device or user to make Roomba+ act on a robot.

A flaw in the robot's firmware, the iRobot cloud or the iRobot app is
iRobot's; a flaw in Home Assistant itself goes to
[Home Assistant](https://www.home-assistant.io/security/).

## What Roomba+ talks to

- **Classic robots:** the robot itself, on your local network (MQTT over
  TLS on port 8883). The robot presents a self-signed certificate, so it
  is not checked against a certificate authority; that is how every local
  client of these robots works.
- **iRobot's public parts and help pages** for the robot's model
  (`content-prod.iot.irobotapi.com`), once per start, with the model
  number and Home Assistant's language and country; no account needed.
- **The iRobot cloud**, only when you add an iRobot account, and only the
  servers the iRobot app uses, with certificates checked. Prime robots
  always need it.

Nothing else. Roomba+ fetches no code at runtime; its requirements are
pinned in `manifest.json`. The same in machine-readable form, with what is
stored and served: [`disclosure.yaml`](disclosure.yaml).

Stable releases are built only from `main`, with signed build provenance:
`gh attestation verify ha_roomba_plus.zip -R johnnyh1975/ha_roomba_plus`.
