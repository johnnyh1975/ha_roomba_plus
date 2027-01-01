"""The recording of each robot's last mission: made by itself, kept in one file, shared by hand.

Why: docs/development/diagnostics.md#the-last-mission-is-recorded-by-itself
"""

from __future__ import annotations

import json
import logging
import time
from collections import deque
from datetime import timedelta
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import urlencode

from aiohttp import web
from homeassistant.components.http import HomeAssistantView
from homeassistant.components.http.auth import async_sign_path
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, __version__ as HA_VERSION
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.loader import async_get_loaded_integration
from homeassistant.util import dt as dt_util

from . import capabilities, mission_recorder
from .const import (
    CONF_RECORD_LAST_MISSION,
    DEFAULT_RECORD_LAST_MISSION,
    DOMAIN,
    ISSUE_TRACKER_URL,
    model_number,
)
from .expected_errors import RESTORE_ERRORS, STORE_ERRORS, log_unexpected
from .mission_recorder import MissionRecording
from .mission_status import MissionStatus
from .reported_state import loaded_data, roomba_reported_state

if TYPE_CHECKING:
    from .models import RoombaConfigEntry

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY_PREFIX: Final = "roomba_plus_last_mission"
_HA_STORE_VERSION: Final = 1

#: How long a recording goes on after the robot closed its mission: until what Roomba+ makes of the
#: end has happened, and over a pause between two rooms.
TAIL_SEC: Final = 600
#: The timeline can be ahead of the state that opens the mission.
_AHEAD_SEC: Final = 120

#: Driving home or emptying the bin alone is no mission.
_NO_MISSION: Final = frozenset({"none", "dock", "evac"})

DOWNLOAD_URL: Final = "/api/roomba_plus/last_mission/{entry_id}"
LINK_VALID: Final = timedelta(minutes=30)

_DATA_KEY: Final = f"{DOMAIN}_last_missions"


class LastMission:
    """Records each mission of one robot and keeps the newest."""

    def __init__(self, hass: HomeAssistant, config_entry: RoombaConfigEntry) -> None:
        self._hass = hass
        self._entry = config_entry
        self._is_prime = capabilities.of(config_entry).is_prime
        self._store: Store[dict[str, Any]] = Store(
            hass, _HA_STORE_VERSION, f"{STORAGE_KEY_PREFIX}_{config_entry.entry_id}"
        )
        #: The mission being recorded, its tail included.
        self._running: MissionRecording | None = None
        self._from_start = False
        #: Classic: takes the state before each message; the client has merged it when we hear of it.
        self._next: MissionRecording | None = None
        #: Whether the robot was seen without a mission, so that the next one is seen from its start.
        self._was_idle = False
        self._ahead: deque[tuple[float, str, Any]] = deque(maxlen=10)
        self._unsub: list[CALLBACK_TYPE] = []
        self._unsub_tail: CALLBACK_TYPE | None = None

    # -- on and off ---------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return bool(self._entry.options.get(CONF_RECORD_LAST_MISSION, DEFAULT_RECORD_LAST_MISSION))

    async def async_apply_option(self) -> None:
        """Listen, or stop and delete what was kept, as the option says."""
        if not self.enabled:
            self._detach()
            self._running = None
            try:
                await self._store.async_remove()
            except STORE_ERRORS:
                _LOGGER.warning("The recording of the last cleaning could not be deleted", exc_info=True)
        elif not self._unsub:
            self._attach()

    @callback
    def _attach(self) -> None:
        self._was_idle = False
        self._next = None
        self._ahead.clear()
        if self._is_prime:
            mission_recorder.prime_listeners(self._hass)[self._entry.entry_id] = self._on_prime
            self._unsub.append(self._leave_prime)
            state = mission_recorder.prime_shadows(self._entry).get("ro-currentstate")
        else:
            roomba = self._entry.runtime_data.roomba
            if roomba is None:
                return
            self._unsub.append(roomba.register_on_message_callback(self._on_classic))
            state = roomba_reported_state(roomba)
        self._unsub.append(
            self._hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self._async_on_stop)
        )
        self._follow(MissionStatus.of(state).cycle)
        if not self._is_prime and self._running is None:
            self._note_state()

    @callback
    def _leave_prime(self) -> None:
        mission_recorder.prime_listeners(self._hass).pop(self._entry.entry_id, None)

    @callback
    def _detach(self) -> None:
        for unsub in self._unsub:
            unsub()
        self._unsub.clear()
        self._cancel_tail()

    async def _async_on_stop(self, _event: Event) -> None:
        await self._async_keep()

    async def async_stop(self) -> None:
        """On unload: keep what there is of a running mission."""
        _kept(self._hass).pop(self._entry.entry_id, None)
        self._detach()
        await self._async_keep()

    # -- what the robot says ------------------------------------------------

    @callback
    def _on_classic(self, message: Any) -> None:
        try:
            reported = (message.get("state") or {}).get("reported")
            self._follow(MissionStatus.of(reported).cycle)
            if self._running is not None:
                self._running.add(message)
            else:
                self._note_state()
        except Exception:  # noqa: BLE001 - a recording must never break the robot
            log_unexpected(_LOGGER, "Last mission: a message was not kept")

    @callback
    def _on_prime(self, source: str, payload: Any, shadow: str | None) -> None:
        """From the coordinators, before they merge it."""
        if shadow == "ro-currentstate":
            self._follow(MissionStatus.of(payload).cycle)
        if self._running is None:
            if source == "timeline":
                self._ahead.append((time.monotonic(), source, payload))
        elif shadow is not None:
            self._running.add_shadow(shadow, payload)
        else:
            self._running.add_payload(source, payload)

    @callback
    def _note_state(self) -> None:
        """Classic without a mission: the state the next message will change."""
        recording = self._new()
        recording.initial = recording.clean_reported(
            roomba_reported_state(self._entry.runtime_data.roomba)
        )
        self._next = recording

    def _new(self) -> MissionRecording:
        return MissionRecording(mission_recorder.robot_ids(self._entry))

    @callback
    def _follow(self, cycle: str) -> None:
        """Begin with a mission, and end a while after it. An empty cycle says nothing.

        By the robot's own word, not by what Roomba+ makes of it: that may be what went wrong.
        """
        if not cycle:
            return
        if cycle not in _NO_MISSION:
            self._cancel_tail()
            if self._running is None:
                self._begin()
        elif cycle == "none":
            self._was_idle = True
            if self._running is not None and self._unsub_tail is None:
                self._unsub_tail = async_call_later(self._hass, TAIL_SEC, self._async_tail_over)

    @callback
    def _begin(self) -> None:
        self._from_start = self._was_idle
        version = str(async_get_loaded_integration(self._hass, DOMAIN).version or "") or None
        if self._is_prime:
            now = time.monotonic()
            shadows = mission_recorder.prime_shadows(self._entry)
            ahead = [a for a in self._ahead if now - a[0] <= _AHEAD_SEC]
            self._ahead.clear()
            recording = self._new()
            recording.begin(
                mission_recorder.header(
                    self._entry, shadows.get("ro-currentstate") or {}, version,
                ),
                {"shadows": recording.clean_shadows(shadows)}, None,
            )
            for _at, source, payload in ahead:
                recording.add_payload(source, payload)
        else:
            if self._next is None:
                self._note_state()
            recording = self._next or self._new()
            self._next = None
            recording.begin(
                mission_recorder.header(
                    self._entry, roomba_reported_state(self._entry.runtime_data.roomba), version,
                ),
                recording.initial, mission_recorder.classic_rooms(self._entry),
            )
        self._running = recording

    @callback
    def _cancel_tail(self) -> None:
        if self._unsub_tail is not None:
            self._unsub_tail()
            self._unsub_tail = None

    async def _async_tail_over(self, _now: Any) -> None:
        self._unsub_tail = None
        await self._async_keep()

    # -- what is kept -------------------------------------------------------

    def _report(self, recording: MissionRecording) -> dict[str, Any]:
        return {**recording.report(), "automatic": True, "from_start": self._from_start}

    async def _async_keep(self) -> None:
        """Write the mission over the one before."""
        recording, self._running = self._running, None
        if recording is None:
            return
        recording.stop()
        try:
            await self._store.async_save(self._report(recording))
        except STORE_ERRORS:
            _LOGGER.warning("The recording of the last cleaning could not be stored", exc_info=True)

    async def async_latest(self) -> dict[str, Any] | None:
        """The running mission so far, else the last one; None without one."""
        if self._running is not None:
            return self._report(self._running)
        if not self.enabled:
            return None
        try:
            return await self._store.async_load()
        except RESTORE_ERRORS:
            _LOGGER.warning("The recording of the last cleaning could not be read", exc_info=True)
            return None


def _kept(hass: HomeAssistant) -> dict[str, LastMission]:
    found: dict[str, LastMission] = hass.data.setdefault(_DATA_KEY, {})
    return found


def of(hass: HomeAssistant, entry_id: str) -> LastMission | None:
    """This robot's, while its entry is loaded."""
    return _kept(hass).get(entry_id)


async def async_setup(hass: HomeAssistant, entry: RoombaConfigEntry) -> None:
    """Record this robot's missions until its entry is unloaded, as long as the option is on."""
    last = LastMission(hass, entry)
    _kept(hass)[entry.entry_id] = last
    entry.async_on_unload(last.async_stop)
    entry.async_on_unload(entry.add_update_listener(_async_options_changed))
    await last.async_apply_option()


async def _async_options_changed(hass: HomeAssistant, entry: RoombaConfigEntry) -> None:
    last = of(hass, entry.entry_id)
    if last is not None:
        await last.async_apply_option()


# -- sharing ----------------------------------------------------------------


def file_name(report: dict[str, Any]) -> str:
    """With the day it was recorded."""
    started = dt_util.parse_datetime(str(report.get("started_at") or ""))
    day = f"_{dt_util.as_local(started):%Y-%m-%d_%H-%M}" if started is not None else ""
    return f"roomba_plus_cleaning{day}.json"


def download_path(hass: HomeAssistant, entry_id: str) -> str:
    """The address of the file, signed for whoever has the dialog open."""
    return async_sign_path(hass, DOWNLOAD_URL.format(entry_id=entry_id), LINK_VALID)


def issue_url(entry: RoombaConfigEntry, report: dict[str, Any]) -> str:
    """The bug report with what Roomba+ knows filled in, by the field ids of
    `.github/ISSUE_TEMPLATE/bug_report.yml`. In English, as the form is.
    """
    robot = report.get("robot") or {}
    data = loaded_data(entry)
    state: Any = {}
    if data is not None:
        state = (
            mission_recorder.prime_shadows(entry).get("ro-currentstate")
            if robot.get("generation") == "prime" else roomba_reported_state(data.roomba)
        )
    serial = data.prime_serial_info if data is not None else None
    sku = model_number(state or {}) or (serial.sku if serial is not None else None)
    if robot.get("generation") == "prime":
        connection = "Prime (iRobot cloud)"
    elif robot.get("cloud"):
        connection = "Classic (local) with an iRobot account"
    else:
        connection = "Classic (local)"
    firmware = robot.get("firmware")
    query = {
        "template": "bug_report.yml",
        "title": "A cleaning went wrong: ",
        "version": robot.get("integration") or "",
        "ha_version": HA_VERSION,
        "robot": ", ".join(
            part for part in (sku, f"firmware {firmware}" if firmware else None) if part
        ),
        "generation": connection,
        "what": (
            "**What happened:**\n\n\n**What I expected:**\n\n\n"
            f"**Recording:** drag the downloaded file {file_name(report)} here\n"
        ),
    }
    return f"{ISSUE_TRACKER_URL}/new?{urlencode(query)}"


class LastMissionView(HomeAssistantView):
    """The recording as a file, for administrators."""

    url = DOWNLOAD_URL
    name = "api:roomba_plus:last_mission"

    async def get(self, request: web.Request, entry_id: str) -> web.Response:
        if not request["hass_user"].is_admin:
            return web.Response(status=HTTPStatus.UNAUTHORIZED)
        hass: HomeAssistant = request.app["hass"]
        last = of(hass, entry_id)
        report = await last.async_latest() if last is not None else None
        if report is None:
            return web.Response(status=HTTPStatus.NOT_FOUND)
        body = await hass.async_add_executor_job(lambda: json.dumps(report, indent=1))
        return web.Response(
            text=body, content_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{file_name(report)}"'},
        )
