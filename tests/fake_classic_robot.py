"""A fake Classic robot: commands go through roombapy for real and get the answer the
recordings show. `attach(client)` gives a real `RoombaClient` this object as its MQTT
client. What it answers, and from which recording:
docs/development/tests.md#the-fake-classic-robot"""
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
