"""A fake Classic robot: commands go through roombapy for real and get
the answer the recordings show.

WHY. A test that checks a room clean replaces `send_command` with a mock
and compares the payload. That proves the payload builder, not that the
service reached it, that roombapy accepted it, or that what the robot
answers is followed as a mission. tests/replay.py already feeds what a
robot says through the real roombapy client; this closes the other
direction, as tests/fake_irobot_cloud.py does for the cloud.

HOW. `attach(client)` gives a real `RoombaClient` this object as its
MQTT client, so `send_command` builds its JSON and checks its region
scope as on a robot, and `publish` arrives here. A command is kept in
`commands`, and the robot answers through `client._handle_message`, the
method the MQTT read loop calls.

WHAT IT ANSWERS, AND FROM WHERE. Only what a recording shows:
- `start` from the dock, with or without regions: the command echoed as
  `lastCommand`, then `cycle: clean` with `phase: charge` and the
  sender as initiator, then `phase: run` with `nMssn` one higher, the
  command's time as `mssnStrtTm` and a new mission id. Seen in every
  Classic recording with a start from the dock: j7, j9, i7 and Braava
  m6 (tests/fixtures/recordings/classic_j9_rooms_one_by_one_with_a_braava.json
  at 47.04–47.774 is one). A 600 skips the `charge` step
  (classic_600_app_no_position.json at 3.184–5.759): `charge_step=False`.
- Anything else (`stop`, `dock`, `pause`, `resume`, a start away from
  the dock): kept in `commands`, no answer. No recording shows the
  robot's answer to these from Home Assistant, so a test cannot lean on
  one; it sends what it needs with `report`.
- Error 224 (*Smart Map localization failed*): not modelled. Field
  reports (#294) show that it happens, not the messages around it.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

from roombapy import RoombaClient


class FakeClassicRobot:
    """The robot behind one RoombaClient."""

    def __init__(self, blid: str, *, charge_step: bool = True) -> None:
        self.blid = blid
        self.charge_step = charge_step
        #: Every command received, as the robot got it (parsed JSON).
        self.commands: list[dict[str, Any]] = []
        self._client: RoombaClient | None = None

    def attach(self, client: RoombaClient) -> None:
        """Be the MQTT session of `client`: it counts as connected and
        publishes here."""
        self._client = client
        client._client = self  # noqa: SLF001 -- the seam roombapy publishes through
        client._connected = True  # noqa: SLF001

    def report(self, reported: dict[str, Any]) -> None:
        """One state message from the robot."""
        assert self._client is not None, "attach() first"
        payload = json.dumps({"state": {"reported": reported}}).encode()
        self._client._handle_message(f"$aws/things/{self.blid}/shadow/update", payload)  # noqa: SLF001

    # -- what roombapy calls -----------------------------------------

    async def publish(self, topic: str, payload: str) -> None:
        if topic != "cmd":
            return
        command = json.loads(payload)
        self.commands.append(command)
        if command.get("command") == "start" and self._docked():
            # After the publish returns, as a real answer comes in on
            # the read loop, not inside the sender's call.
            asyncio.get_running_loop().call_soon(self._start, command)

    # -- answers -----------------------------------------------------

    def _status(self) -> dict[str, Any]:
        assert self._client is not None
        return dict(self._client.master_state.get("state", {}).get("reported", {})
                    .get("cleanMissionStatus") or {})

    def _docked(self) -> bool:
        status = self._status()
        return status.get("cycle") == "none" and status.get("phase") == "charge"

    def _start(self, command: dict[str, Any]) -> None:
        self.report({"lastCommand": command})
        status = self._status()
        initiator = command.get("initiator", "localApp")
        if self.charge_step:
            self.report({"cleanMissionStatus": {
                **status, "cycle": "clean", "phase": "charge", "initiator": initiator,
            }})
        number = int(status.get("nMssn") or 0) + 1
        self.report({"cleanMissionStatus": {
            **status, "cycle": "clean", "phase": "run", "initiator": initiator,
            "nMssn": number, "mssnStrtTm": int(command.get("time") or 0),
            "missionId": f"mission-{number}",
        }})
