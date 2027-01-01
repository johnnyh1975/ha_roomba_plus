"""Records a mission as the robot reports it, for tests (`tests/replay.py`).

Here when asked; `last_mission.py` records every mission with the same class. Kept is what the code reads, by a list of allowed keys. Never names, addresses or outlines; map ids become
`map-1`. Positions are kept, without their map.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from . import capabilities
from .debug_capture import redact_text
from .expected_errors import log_unexpected
from .redaction import _is_secret_key
from .reported_state import loaded_data, roomba_reported_state

if TYPE_CHECKING:
    from .robot_map import MapRegion
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

FORMAT_VERSION = 1
DEFAULT_MINUTES = 180
#: A day of rooms one after another. MAX_MESSAGES bounds the memory; the
#: recordings so far had up to about 100 messages an hour.
MAX_MINUTES = 720
MAX_MESSAGES = 20_000

#: Top-level keys of the reported state a recording keeps. Not among them:
#: network, name, and the schedule, which tells when nobody is home.
REPORTED_KEYS: frozenset[str] = frozenset({
    "batPct", "batInfo", "batteryType", "bbchg", "bbchg3", "bbmssn",
    "bbnav", "bbpause", "bbrstinfo", "bbrun", "bin", "binPause", "cap",
    "carpetBoost", "cleanMissionStatus", "detectedPad", "dock",
    "ecoCharge", "lastCommand", "lidOpen", "mapUploadAllowed",
    "missionTelemetry", "mopReady", "mssnNavStats", "noAutoPasses",
    "openOnly", "padWetness", "pmapLearningAllowed", "pmaps", "pose",
    "rankOverlap", "runtimeStats", "schedHold", "tankLvl", "tankPresent",
    "twoPass", "vacHigh", "wifistat",
})

#: Keys whose string value is a map id.
_MAP_ID_KEYS: frozenset[str] = frozenset({
    "pmap_id", "p2map_id", "pmapId", "p2mapId", "mapId", "confirmedMapId",
})

#: Left out at every depth: a room's outline is the map.
_DROPPED_KEYS: frozenset[str] = frozenset({"poly"})

#: The Prime shadows a recording keeps, through `REPORTED_KEYS`.
PRIME_SHADOWS: tuple[str, ...] = ("ro-currentstate", "ro-stats")

#: Prime's own spelling of a counter Classic calls `runtimeStats`.
_PRIME_KEYS: frozenset[str] = frozenset({"runtimestats"})


def _is_name_key(key: str) -> bool:
    """`name`, `region_name`, `roomName`, `pmapName` -- not `nMssn`."""
    return key.lower().endswith("name")


class MissionRecording:
    """One robot's recording."""

    def __init__(self, robot_ids: tuple[str, ...]) -> None:
        self._robot_ids = robot_ids
        #: The last history kept whole, and where: the cloud sends the same one many times.
        self._history: tuple[int, Any] | None = None
        self._maps: dict[str, str] = {}
        self.header: dict[str, Any] = {}
        self.initial: dict[str, Any] = {}
        self.rooms: list[dict[str, Any]] = []
        self.messages: list[dict[str, Any]] = []
        self.dropped = 0
        self.started_at: datetime | None = None
        self.stopped_at: datetime | None = None
        #: `time.monotonic()` at the start: the seconds in each message
        #: are counted from here, so a clock change cannot reorder them.
        self._t0 = 0.0
        self._unsub_message: Callable[[], None] | None = None
        self._unsub_timer: CALLBACK_TYPE | None = None
        self._active = False

    @property
    def running(self) -> bool:
        return self._active


    def _map(self, value: str) -> str:
        if value not in self._maps:
            self._maps[value] = f"map-{len(self._maps) + 1}"
        return self._maps[value]

    def _clean(self, value: Any, key: str | None = None) -> Any:
        if isinstance(value, dict):
            out: dict[str, Any] = {}
            for k, v in value.items():
                name = str(k)
                if key == "pmaps_entry":
                    # A pmaps entry is {map id: version}.
                    out[self._map(name)] = self._clean(v, name)
                    continue
                if _is_secret_key(name) or _is_name_key(name) or name in _DROPPED_KEYS:
                    continue
                if key == "dock" and name == "id":
                    # The Clean Base's serial number.
                    continue
                out[name] = self._clean(v, name)
            return out
        if isinstance(value, list):
            child = "pmaps_entry" if key == "pmaps" else key
            return [self._clean(v, child) for v in value]
        if isinstance(value, str):
            if key in _MAP_ID_KEYS:
                return self._map(value)
            return redact_text(value, self._robot_ids)
        return value

    def clean_reported(self, reported: Any) -> dict[str, Any]:
        """The kept part of one reported state, cleaned."""
        if not isinstance(reported, dict):
            return {}
        return {
            k: self._clean(v, k) for k, v in reported.items()
            if k in REPORTED_KEYS or k in _PRIME_KEYS
        }

    def clean_shadows(self, shadows: Any) -> dict[str, dict[str, Any]]:
        """The kept Prime shadows, each cleaned like a reported state."""
        if not isinstance(shadows, dict):
            return {}
        kept = {name: self.clean_reported(shadows.get(name)) for name in PRIME_SHADOWS}
        return {name: reported for name, reported in kept.items() if reported}

    def clean_rooms(self, regions: Iterable[MapRegion] | None) -> list[dict[str, Any]]:
        """The cloud's rooms of the active map, without their names.

        After `clean_reported` on the first state, so a map id already
        seen in `pmaps` gets the same placeholder here.
        """
        return [
            {
                "id": region.id,
                "pmap_id": self._map(region.map_id) if region.map_id else None,
                "region_type": region.kind,
                "time_estimates": {
                    "one_pass_sec": region.one_pass_sec, "two_pass_sec": region.two_pass_sec,
                },
            }
            for region in regions or () if region.id
        ]


    def _keep(self, message: dict[str, Any]) -> None:
        if len(self.messages) >= MAX_MESSAGES:
            self.dropped += 1
            return
        self.messages.append({"t": round(time.monotonic() - self._t0, 3), **message})

    def add(self, decoded: Any) -> None:
        """One message as roombapy delivered it to its callbacks."""
        if not isinstance(decoded, dict):
            return
        reported = (decoded.get("state") or {}).get("reported")
        kept = self.clean_reported(reported)
        if kept:
            self._keep({"reported": kept})

    def add_shadow(self, shadow: str, reported: Any) -> None:
        """One Prime shadow update, the delta as it arrived."""
        if shadow not in PRIME_SHADOWS:
            return
        kept = self.clean_reported(reported)
        if kept:
            self._keep({"source": "shadow", "shadow": shadow, "reported": kept})

    def add_payload(self, source: str, payload: Any) -> None:
        """One Prime timeline delta or history read, kept whole and cleaned. A history read
        again unchanged only points to the message that has it.
        """
        if not isinstance(payload, (dict, list)):
            return
        kept = self._clean(payload)
        if source == "history":
            if self._history is not None and self._history[1] == kept:
                kept = {"same_as_message": self._history[0]}
            else:
                self._history = (len(self.messages), kept)
        self._keep({"source": source, "payload": kept})

    @callback
    def begin(
        self, header: dict[str, Any], initial: dict[str, Any], rooms: list[MapRegion] | None,
    ) -> None:
        """From now on, with `initial` already cleaned."""
        self.header = header
        self.initial = initial
        self.rooms = self.clean_rooms(rooms)
        self.started_at = dt_util.utcnow()
        self._t0 = time.monotonic()
        self._active = True

    @callback
    def start(
        self, hass: HomeAssistant, roomba: Any, header: dict[str, Any],
        initial: dict[str, Any], minutes: int,
        rooms: list[MapRegion] | None = None,
    ) -> None:
        """Record for `minutes` at most.

        A Classic robot (`roomba` given) is listened to through its client;
        `initial` is its reported state. A Prime robot's coordinators hand
        their messages over (`note`); `initial` is its shadows.
        """
        self.begin(
            header,
            self.clean_reported(initial) if roomba is not None
            else {"shadows": self.clean_shadows(initial)},
            rooms,
        )
        if roomba is not None:
            self._unsub_message = roomba.register_on_message_callback(self.add)

        @callback
        def _expire(_now: Any) -> None:
            self._unsub_timer = None
            self.stop()

        self._unsub_timer = async_call_later(hass, minutes * 60, _expire)

    @callback
    def stop(self) -> None:
        """Stop listening; what was kept stays until the next start."""
        if self._unsub_timer is not None:
            self._unsub_timer()
            self._unsub_timer = None
        if self._unsub_message is not None:
            self._unsub_message()
            self._unsub_message = None
        if self._active:
            self._active = False
            self.stopped_at = dt_util.utcnow()

    def report(self) -> dict[str, Any]:
        """What was recorded, for the action's response."""
        def _iso(ts: datetime | None) -> str | None:
            return None if ts is None else ts.isoformat()

        return {
            "format": FORMAT_VERSION,
            "running": self.running,
            "started_at": _iso(self.started_at),
            "stopped_at": _iso(self.stopped_at),
            "robot": dict(self.header),
            "initial": dict(self.initial),
            "rooms": [dict(r) for r in self.rooms],
            "message_count": len(self.messages),
            "dropped_messages": self.dropped,
            "messages": list(self.messages),
        }


_DATA_KEY = f"{DOMAIN}_mission_recordings"
_LISTENERS_KEY = f"{DOMAIN}_mission_recording_listeners"

#: Takes what a Prime coordinator hands over: source, payload, name of the shadow.
PrimeListener = Callable[[str, Any, str | None], None]


def recordings(hass: HomeAssistant) -> dict[str, MissionRecording]:
    """The recordings kept in memory, by entry id."""
    found: dict[str, MissionRecording] = hass.data.setdefault(_DATA_KEY, {})
    return found


def prime_listeners(hass: HomeAssistant) -> dict[str, PrimeListener]:
    """Who else hears every message of a Prime robot, by entry id."""
    found: dict[str, PrimeListener] = hass.data.setdefault(_LISTENERS_KEY, {})
    return found


def robot_ids(entry: RoombaConfigEntry) -> tuple[str, ...]:
    """What a recording of this robot must not contain."""
    blid = entry.runtime_data.blid
    return (blid,) if isinstance(blid, str) and blid else ()


def prime_shadows(entry: RoombaConfigEntry) -> dict[str, Any]:
    """The shadows of a Prime robot as they are now."""
    status = entry.runtime_data.prime_status_coordinator
    return dict((status.data if status is not None else None) or {})


def classic_rooms(entry: RoombaConfigEntry) -> list[MapRegion]:
    """The account's rooms of the map in use; none without an account."""
    cloud = entry.runtime_data.cloud_coordinator
    return list((cloud.regions if cloud is not None else None) or [])


def header(entry: RoombaConfigEntry, reported: dict[str, Any], version: str | None) -> dict[str, Any]:
    data = loaded_data(entry)
    caps = capabilities.of(entry, reported)
    firmware = reported.get("softwareVer")
    capability = data.map_capability.value if data is not None else None
    return {
        "generation": caps.generation,
        "sku_prefix": caps.sku_prefix,
        "firmware": firmware if isinstance(firmware, str) else None,
        "map_capability": capability,
        "cloud": caps.cloud,
        "integration": version,
    }


@callback
def async_start(
    hass: HomeAssistant, entry: RoombaConfigEntry, minutes: int, version: str | None = None
) -> MissionRecording:
    """Start (or restart) the recording of one robot, either generation."""
    found = recordings(hass)
    old = found.get(entry.entry_id)
    if old is not None:
        old.stop()
    data = entry.runtime_data
    recording = MissionRecording(robot_ids(entry))
    if capabilities.of(entry).is_prime:
        shadows = prime_shadows(entry)
        current = shadows.get("ro-currentstate") or {}
        recording.start(hass, None, header(entry, current, version), shadows, minutes)
    else:
        reported = roomba_reported_state(data.roomba)
        recording.start(
            hass, data.roomba, header(entry, reported, version), reported, minutes,
            classic_rooms(entry),
        )
    found[entry.entry_id] = recording
    return recording


@callback
def async_stop_for_entry(hass: HomeAssistant, entry_id: str) -> None:
    """On unload: stop recording, keep what was recorded.

    The robot's client goes with the entry, so nothing more arrives; but
    a reload is no reason to lose a mission someone was recording -- it
    can still be fetched afterwards.
    """
    recording = recordings(hass).get(entry_id)
    if recording is not None:
        recording.stop()


def note(hass: Any, entry_id: str, source: str, payload: Any, shadow: str | None = None) -> None:
    """A Prime coordinator hands over one message, before it takes it in itself.

    Called on every shadow update and timeline delta, and never raises into the coordinator.
    """
    if hass is None:
        return
    try:
        listener = hass.data.get(_LISTENERS_KEY, {}).get(entry_id)
        if listener is not None:
            listener(source, payload, shadow)
    except Exception:  # noqa: BLE001 - a recording must never break the robot
        log_unexpected(_LOGGER, "Last mission: a %s message was not kept", source)
    try:
        found = hass.data.get(_DATA_KEY)
        recording = found.get(entry_id) if found else None
        if recording is None or not recording.running:
            return
        if source == "shadow" and shadow is not None:
            recording.add_shadow(shadow, payload)
        else:
            recording.add_payload(source, payload)
    except Exception:  # noqa: BLE001 - a recording must never break the robot
        log_unexpected(_LOGGER, "Mission recording: a %s message was not kept", source)
