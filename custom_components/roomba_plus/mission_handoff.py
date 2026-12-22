"""When a Classic robot is ready for its next mission.

A SCRIPT THAT SENDS ROOM AFTER ROOM needs to know when the robot will
take the next one. Docked is not enough. After every mission a Smart Map
robot saves its map (`notReady` 39, "Saving map"), loads it again (68,
"Downloading map", with a new `pmaps` version) and only then reports 0.
Between the two it reports 0 for a moment. A command in that window was
accepted and dropped: the robot went back to charging and the room
counted as done (@msva17, J9+ and Braava jet m6 taking turns, #286).

In the recordings the map work starts up to a minute after the dock
(a J9+ reports 0 for 30 s first) and ends 25-110 s after it; an i7
loaded its map twice, 14 s apart. Hence: after a mission, ready once
the map has been loaded again and `notReady` has stayed 0 for
READY_HOLD_SEC; a robot without a Smart Map, or one whose map work does
not show within SETTLE_MAX_SEC, only needs the hold.

Pure: fed with the robot's messages and a clock, no Home Assistant.
"""

from __future__ import annotations

from typing import Any, Final

#: `notReady` while the robot saves its map after a mission.
NOT_READY_MAP_SAVING: Final = 39
#: `notReady` while the robot loads its map again after a mission.
NOT_READY_MAP_LOADING: Final = 68
#: Not ready because of its map work: `waiting_for` says `map`, not
#: `robot` (the card asked, 11.12.).
NOT_READY_MAP_WORK: Final = frozenset({NOT_READY_MAP_SAVING, NOT_READY_MAP_LOADING})
#: How long `notReady` must stay 0: the flashes between the map's save
#: and its load last under a second; an i7's second load came 14 s after
#: the first.
READY_HOLD_SEC: Final = 15.0
#: A Smart Map robot whose map work has not shown by then is not waited
#: for any longer.
SETTLE_MAX_SEC: Final = 300.0

#: Why the robot is not ready: the `waiting_for` attribute.
WAITING_MISSION: Final = "mission"
WAITING_DOCK: Final = "dock"
WAITING_MAP: Final = "map"
WAITING_ROBOT: Final = "robot"
WAITING_SETTLE: Final = "settle"
WAITING_FOR: Final = (
    WAITING_MISSION, WAITING_DOCK, WAITING_MAP, WAITING_ROBOT, WAITING_SETTLE,
)


class ReadyForMission:
    """Whether a Classic robot will take a new mission now."""

    def __init__(self, smart_map: bool, now: float) -> None:
        self._smart_map = smart_map
        self._cycle = "none"
        self._phase = ""
        self._not_ready = 0
        #: When `notReady` last became 0; at the start, long enough ago.
        self._zero_since: float | None = now - READY_HOLD_SEC
        #: Since when the robot has been back from a mission, while its
        #: map work is not done.
        self._settling_since: float | None = None
        self._map_loaded = False
        self._pmaps: Any = None
        #: The open cycle cleaned (`run`): only then is there map work
        #: after it. Emptying the bin (`evac`) or being sent home leaves
        #: none, and waiting the five minutes for it held a start back
        #: for nothing (review of C10/C11, C5).
        self._ran = False

    def message(self, reported: dict[str, Any], now: float) -> None:
        """One message from the robot, as it arrived."""
        if "pmaps" in reported:
            if self._settling_since is not None and self._pmaps is not None and (
                reported["pmaps"] != self._pmaps
            ):
                self._map_loaded = True
            self._pmaps = reported["pmaps"]
        status = reported.get("cleanMissionStatus")
        if not isinstance(status, dict):
            return
        cycle = status.get("cycle") or "none"
        phase = status.get("phase") or ""
        if cycle != "none":
            self._settling_since = None
            self._ran = self._ran or phase == "run"
        else:
            if self._cycle != "none" and self._smart_map and self._ran:
                # Back from a mission: its map work is still to come.
                self._settling_since = now
                self._map_loaded = False
            self._ran = False
        self._cycle = cycle
        self._phase = phase
        not_ready = status.get("notReady") or 0
        if not_ready == NOT_READY_MAP_LOADING and self._settling_since is not None:
            self._map_loaded = True
        if not_ready != 0:
            self._zero_since = None
        elif self._not_ready != 0 or self._zero_since is None:
            self._zero_since = now
        self._not_ready = not_ready

    def waiting_for(self, now: float) -> str | None:
        """None when ready, else what it waits for (WAITING_FOR)."""
        if self._cycle != "none":
            return WAITING_MISSION
        if self._phase != "charge":
            return WAITING_DOCK
        if self._not_ready in NOT_READY_MAP_WORK:
            return WAITING_MAP
        if self._not_ready != 0:
            return WAITING_ROBOT
        if self._settling_since is not None:
            if not self._map_loaded and now - self._settling_since < SETTLE_MAX_SEC:
                return WAITING_MAP
        if self._zero_since is None or now - self._zero_since < READY_HOLD_SEC:
            return WAITING_SETTLE
        return None

    def next_change(self, now: float) -> float | None:
        """When waiting_for() may change without a message: for a timer."""
        moments = []
        if self._zero_since is not None:
            moments.append(self._zero_since + READY_HOLD_SEC)
        if self._settling_since is not None and not self._map_loaded:
            moments.append(self._settling_since + SETTLE_MAX_SEC)
        later = [m for m in moments if m > now]
        return min(later) if later else None
