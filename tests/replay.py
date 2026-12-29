"""Replay what a Classic robot said through the real integration (4.7.0).

WHY. The field fixes of 4.5 and 4.6 were checked against logs of the
integration's decisions, and the replays built from them drove one
callback with hand-made dependencies (tests/test_replay_field_mission.py).
That proves the callback; it does not prove the setup wired it, that the
other callbacks on the same message agree, or that the stores hold what
the callback left in them. A field regression has come through each of
those gaps at least once.

HOW. A robot entry is set up through Home Assistant's own entry manager
with a REAL roombapy client that never connects: `_phase_connect` is the
only phase replaced, and it builds the client the way the real one does.
Messages go in through `RoombaClient._handle_message`, the method the
MQTT read loop calls, so the library's state machine merges them and
fans them out to every callback the setup registered, in order.

TIME. One clock for the whole integration: every module that reads
`time.time()` or `time.monotonic()` -- directly or through an imported
`monotonic` -- reads `ReplayClock` instead, so a mission of an hour runs
in milliseconds and the gates that wait seconds see them pass. Every
robot in a test shares it, and each counts its own seconds from when its
replay began. The event loop keeps its own clock; patching
`time.monotonic` itself would stall every `asyncio.sleep`.

WHAT IS NOT REAL. Entity platforms are not set up (no entities, only the
vacuum's registry entry so the actions can be targeted), and nothing is
sent to a robot or fetched from the internet. A cloud account is
optional: given `cloud_pmaps`, the real cloud coordinator runs with only
its fetch replaced, answering with those maps -- rooms and time
estimates come from there, as on a robot with a Smart Map.
"""

from __future__ import annotations

import inspect
import json
import sys
from datetime import UTC, datetime
import time as _real_time
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry
from roombapy import RoombaClient

import custom_components.roomba_plus as integration
from custom_components.roomba_plus import parts_catalog
from custom_components.roomba_plus.cloud_coordinator import IrobotCloudCoordinator
from custom_components.roomba_plus.const import DOMAIN
from custom_components.roomba_plus.reported_state import roomba_reported_state

from tests.fake_classic_robot import FakeClassicRobot
from tests.fake_irobot_cloud import FakeIRobotCloud

BLID = "0123456789ABCDEF"
HOST = "192.0.2.10"

#: Wall-clock start of every replay: 2026-09-18 16:09:41 UTC, the start
#: of the Thonno mission the first replay rebuilds.
EPOCH = 1_789_747_781.0


class ReplayClock:
    """Stands in for the `time` module wherever the integration reads it."""

    def __init__(self) -> None:
        self.elapsed = 0.0
        #: Wall-clock second the replay starts at. A recording moves it to
        #: its own start (setup_from), so the robot's timestamps -- a
        #: mission's `mssnStrtTm`, a command's `time` -- fall where they
        #: fell in the field and a duration counts what the robot did.
        self.epoch = EPOCH

    def move_to(self, elapsed: float) -> None:
        assert elapsed >= self.elapsed, "a replay does not go back in time"
        self.elapsed = elapsed

    def time(self) -> float:
        return self.epoch + self.elapsed

    def monotonic(self) -> float:
        return 10_000.0 + self.elapsed

    def __getattr__(self, name: str) -> Any:
        return getattr(_real_time, name)


def shared_clock(hass: HomeAssistant) -> ReplayClock:
    """One clock per test: every robot in it lives in the same time."""
    clock: ReplayClock = hass.data.setdefault("roomba_plus_replay_clock", ReplayClock())
    return clock


def _bound_to_clock(value: Any, name: str) -> bool:
    """A clock method a previous replay in the same test installed."""
    return getattr(value, "__name__", None) == name and isinstance(
        getattr(value, "__self__", None), ReplayClock
    )


def _install_clock(monkeypatch: pytest.MonkeyPatch, clock: ReplayClock) -> None:
    # HOME ASSISTANT'S OWN CLOCK TOO: a stored mission ends at
    # `dt_util.utcnow()`, and against the robot's start that must be the
    # replay's time, not the day the test runs.
    monkeypatch.setattr(dt_util, "utcnow", lambda: datetime.fromtimestamp(clock.time(), UTC))
    monkeypatch.setattr(
        dt_util, "now",
        lambda time_zone=None: datetime.fromtimestamp(
            clock.time(), time_zone or dt_util.get_default_time_zone()),
    )
    prefix = f"{integration.__name__}."
    for name, module in list(sys.modules.items()):
        if module is None or not (name == integration.__name__ or name.startswith(prefix)):
            continue
        for attr, value in list(vars(module).items()):
            if value is _real_time or isinstance(value, ReplayClock):
                monkeypatch.setattr(module, attr, clock)
            elif value is _real_time.monotonic or _bound_to_clock(value, "monotonic"):
                monkeypatch.setattr(module, attr, clock.monotonic)
            elif value is _real_time.time or _bound_to_clock(value, "time"):
                monkeypatch.setattr(module, attr, clock.time)


def _in_a_fixed_order(hass: HomeAssistant) -> None:
    """Sort Home Assistant's timers, those due at the same moment by name.

    The 30 s recheck of a held mission end counts the recharge on, and the
    progress sensors read it on a 30 s timer of their own. Which of the
    two ran first changed from run to run, and now and then showed
    `estimated_end_time` a minute later."""
    def key(handle: Any) -> tuple[float, str]:
        job = handle._args[0] if handle._args else handle._callback
        return handle.when(), str(getattr(job, "name", job)).split(" at 0x")[0]

    # Sorted by time it is still the heap the loop keeps it as.
    hass.loop._scheduled.sort(key=key)  # type: ignore[attr-defined]


def _only_platforms(
    hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch, platforms: tuple[str, ...],
    *, before: Any = None,
) -> None:
    """Set up only `platforms` of what the integration forwards; `before`
    is called each time, just before they are set up."""
    forward = hass.config_entries.async_forward_entry_setups
    unload = hass.config_entries.async_unload_platforms

    async def _forward(config_entry: Any, wanted: Any) -> None:
        if before is not None:
            before()
        chosen = [p for p in wanted if str(p) in platforms]
        if chosen:
            await forward(config_entry, chosen)

    async def _unload(config_entry: Any, wanted: Any) -> bool:
        chosen = [p for p in wanted if str(p) in platforms]
        return await unload(config_entry, chosen) if chosen else True

    monkeypatch.setattr(hass.config_entries, "async_forward_entry_setups", _forward)
    monkeypatch.setattr(hass.config_entries, "async_unload_platforms", _unload)


Seconds = int | dict[str, int | None] | None


def smart_map(pmap_id: str, rooms: list[tuple[str, str, Seconds]]) -> list[dict[str, Any]]:
    """One cloud Smart Map: `(region id, name, seconds)` per room.

    The shape of `tests/fixtures/irobot_pmaps_i3plus.json`, cut to what the
    mission course reads. Seconds are the one-pass estimate, or a recording's
    `{"one_pass_sec": ..., "two_pass_sec": ...}`; a room without them has no
    estimate the cloud is confident in.
    """
    regions = []
    for rid, name, seconds in rooms:
        region: dict[str, Any] = {"id": rid, "name": name, "region_type": "default"}
        if isinstance(seconds, int):
            seconds = {"one_pass_sec": seconds}
        estimates = []
        for key, two_pass in (("one_pass_sec", False), ("two_pass_sec", True)):
            value = (seconds or {}).get(key)
            if isinstance(value, int):
                estimates.append({
                    "confidence": "GOOD_CONFIDENCE",
                    "params": {"noAutoPasses": True, "twoPass": two_pass},
                    "estimate": value,
                })
        if estimates:
            region["time_estimates"] = estimates
        regions.append(region)
    return [{
        "pmap_id": pmap_id,
        "user_pmapv_id": "260918T160000",
        "active_pmapv_id": "260918T160000",
        "visible": True,
        "active_pmapv_details": {
            "active_pmapv": {"pmap_id": pmap_id, "pmapv_id": "260918T160000",
                             "creator": "user", "proc_state": "OK_Processed"},
            "regions": regions, "zones": [], "keepoutzones": [], "observed_zones": [],
        },
    }]


def _cloud_answering(pmaps: list[dict[str, Any]]) -> type[IrobotCloudCoordinator]:
    class _Cloud(IrobotCloudCoordinator):
        """The real coordinator; only the fetch is replaced."""

        async def async_config_entry_first_refresh(self) -> None:
            self.data = await self._async_update_data()
            self.last_update_success = True

        async def _async_update_data(self) -> dict[str, Any]:
            return {"pmaps": pmaps, "mission_history_raw": [], "parts": {}, "umf": {}}

    return _Cloud


class Replay:
    """One Classic robot, set up for real, fed by hand."""

    def __init__(
        self, hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch,
        *, blid: str = BLID, host: str = HOST,
    ) -> None:
        self.hass = hass
        self.blid = blid
        self.host = host
        self.clock = shared_clock(hass)
        #: Where this robot's own seconds start on the shared clock: a
        #: second robot set up later counts from its own start.
        self._start = self.clock.elapsed
        self._monkeypatch = monkeypatch
        self.client: RoombaClient | None = None
        self.entry: MockConfigEntry | None = None
        self.vacuum_entity_id = ""
        self._timer_start: Any = None
        #: What the robot reports over its last state at the next
        #: connect (restart_at).
        self._on_reconnect: dict[str, Any] | None = None
        #: What it has not reported yet when the setup ends (restart_at).
        self._unknown_on_reconnect: tuple[str, ...] = ()

    @property
    def elapsed(self) -> float:
        """Seconds since this robot's replay began."""
        return self.clock.elapsed - self._start

    async def setup(
        self,
        reported: dict[str, Any],
        *,
        options: dict[str, Any] | None = None,
        title: str = "Robbie",
        cloud_pmaps: list[dict[str, Any]] | None = None,
        cloud: FakeIRobotCloud | None = None,
        cloud_password: str | None = None,
        loads: bool = True,
        robot: FakeClassicRobot | None = None,
        platforms: tuple[str, ...] = (),
        before_platforms: dict[str, Any] | None = None,
    ) -> MockConfigEntry:
        """Set the robot up with `reported` as the state it reported first.

        `cloud`: an iRobot account served by tests/fake_irobot_cloud.py,
        installed by the test on `aioclient_mock`. The cloud coordinator
        then runs whole, its login and requests included; `cloud_pmaps`
        replaces only its fetch. `cloud_password`: what the entry holds,
        when it should differ from what the account accepts. `loads`:
        whether the setup is expected to succeed. `robot`: a
        tests/fake_classic_robot.py robot behind the client, so commands
        reach it through roombapy and it answers; without one the client
        is not connected and a command fails as on a robot that is away.

        `platforms`: entity platforms to set up for real (4.7.0b5), such
        as `("image",)`; the others stay off as before.
        `before_platforms`: a message the robot sends while the platforms
        are still being set up, after the mission callback is listening."""
        mp = self._monkeypatch
        _install_clock(mp, self.clock)
        for fetch in ("async_fetch_help", "async_fetch_catalogue"):
            mp.setattr(parts_catalog, fetch, AsyncMock(return_value={}))
        data = {"blid": self.blid, "host": self.host, "password": "password"}
        if cloud_pmaps is not None:
            mp.setattr(integration, "IrobotCloudCoordinator", _cloud_answering(cloud_pmaps))
            data |= {"irobot_username": "user@example.com", "irobot_password": "password"}
        elif cloud is not None:
            data |= {"irobot_username": cloud.username,
                     "irobot_password": cloud_password or cloud.password}
        self.client = RoombaClient(self.host, self.blid, "password")
        self.send(reported)

        async def _connect(ctx: Any) -> bool:
            # A NEW CLIENT ON EVERY SETUP, as the real phase builds one:
            # a reload gets a fresh client that knows what the robot last
            # reported, and the old one goes with the old entry.
            assert self.client is not None
            if self.client._on_message:
                # Set up before: this is a reload.
                known = roomba_reported_state(self.client)
                if self._on_reconnect is not None:
                    # What the robot did while Home Assistant was away.
                    known = {**known, **self._on_reconnect}
                    self._on_reconnect = None
                for key in self._unknown_on_reconnect:
                    known.pop(key, None)
                self._unknown_on_reconnect = ()
                self.client = RoombaClient(self.host, self.blid, "password")
                self.send(known)
            if robot is not None:
                robot.attach(self.client)
            ctx.roomba = self.client
            ctx.state = roomba_reported_state(self.client)
            return True

        mp.setattr(integration, "_phase_connect", _connect)
        entry = MockConfigEntry(
            domain=DOMAIN, version=25, unique_id=self.blid, title=title,
            data=data, options=options or {},
        )
        entry.add_to_hass(self.hass)
        _only_platforms(
            self.hass, mp, platforms,
            before=None if before_platforms is None else lambda: self.send(before_platforms),
        )
        mp.setattr(self.hass, "http", MagicMock())
        assert await self.hass.config_entries.async_setup(entry.entry_id) is loads
        await self.hass.async_block_till_done()
        self.vacuum_entity_id = er.async_get(self.hass).async_get_or_create(
            "vacuum", DOMAIN, self.blid, config_entry=entry,
        ).entity_id
        self.entry = entry
        return entry

    def send(self, reported: dict[str, Any]) -> None:
        """One state message, as the read loop hands it to roombapy."""
        assert self.client is not None
        payload = json.dumps({"state": {"reported": reported}}).encode()
        self.client._handle_message(f"$aws/things/{self.blid}/shadow/update", payload)

    async def at(self, seconds: float, reported: dict[str, Any]) -> None:
        """Move the clock to `seconds` after the start, then send."""
        self.clock.move_to(self._start + seconds)
        self.send(reported)
        await self.hass.async_block_till_done()

    async def setup_from(
        self, recording: dict[str, Any], *, platforms: tuple[str, ...] = (),
    ) -> MockConfigEntry:
        """Set the robot up as it was when the recording started.

        Its first state is the recording's `initial`. Its rooms, if the
        recording has any, are a cloud map with the recorded ids and
        estimates; the names are made up from the ids, since a recording
        has none (the room course matches rooms by id and estimates by
        the cloud's own name, so any consistent name will do).
        """
        assert recording.get("format") == 1, recording.get("format")
        started = recording.get("started_at")
        if started and self.clock.elapsed == 0.0:
            # The first robot of a test sets the wall clock; a second one
            # lives in the time the first began.
            self.clock.epoch = datetime.fromisoformat(started).timestamp()
        rooms = recording.get("rooms") or []
        pmaps = None
        if rooms:
            pmaps = smart_map(
                str(rooms[0].get("pmap_id") or "map-1"),
                [(r["id"], f"Room {r['id']}", r.get("time_estimates")) for r in rooms],
            )
        return await self.setup(recording["initial"], cloud_pmaps=pmaps, platforms=platforms)

    async def play(self, recording: dict[str, Any], *, freezer: Any = None) -> None:
        """A recording from `mission_recording_get`, message by message.

        With `freezer`, Home Assistant's timers run on the recording's
        time too (run_timers_until), such as the 30 s recheck of a held
        mission end; without it they stand still between messages."""
        assert recording.get("format") == 1, recording.get("format")
        for message in recording["messages"]:
            t = float(message["t"])
            if freezer is not None:
                await self.run_timers_until(t, freezer)
            await self.at(t, message["reported"])

    async def run_timers_until(self, seconds: float, freezer: Any) -> None:
        """Move the clock and Home Assistant's timers together to
        `seconds` after the start, firing what falls due on the way
        (the same steps as PrimeReplay.run_timers_until)."""
        from datetime import timedelta  # noqa: PLC0415

        from pytest_homeassistant_custom_component.common import (  # noqa: PLC0415
            async_fire_time_changed,
        )

        if self._timer_start is None:
            self._timer_start = datetime.now(UTC) - timedelta(seconds=self.elapsed)
        while self.elapsed < seconds:
            step = min(self.elapsed + TIMER_STEP_SEC, seconds)
            self.clock.move_to(self._start + step)
            moment = self._timer_start + timedelta(seconds=step)
            freezer.move_to(moment)
            _in_a_fixed_order(self.hass)
            async_fire_time_changed(self.hass, moment)
            await self.hass.async_block_till_done()

    async def unload(self) -> None:
        assert self.entry is not None
        assert await self.hass.config_entries.async_unload(self.entry.entry_id)
        await self.hass.async_block_till_done()

    async def restart_at(
        self, seconds: float, freezer: Any, reported: dict[str, Any] | None = None,
        *, not_yet: tuple[str, ...] = (),
    ) -> None:
        """Home Assistant stopped now and back at `seconds`: the robot,
        connecting again, reports `reported` over what it last reported;
        `not_yet` names what it has not reported by the end of the setup,
        as on a cold boot."""
        assert self.entry is not None
        await self.unload()
        await self.run_timers_until(seconds, freezer)
        self._on_reconnect = reported
        self._unknown_on_reconnect = not_yet
        assert await self.hass.config_entries.async_setup(self.entry.entry_id)
        await self.hass.async_block_till_done()


# ── Prime (4.7.0b2) ──────────────────────────────────────────────────────────
#
# A Prime robot has no client the integration builds: the account hands
# out a `PrimeRobot`, whose streams are async generators. The fake below
# is that robot with its network replaced -- every stream reads from a
# queue the replay fills, and every read the setup makes answers from
# the state the replay was given. The coordinators, stores and callbacks
# around it are the integration's own, set up through the entry manager.

PRIME_BLID = "0123456789ABCDEF0123456789ABCDEF"


class _Stream:
    """One of the robot's watch_* streams, fed by the replay.

    `join()` returns once the consumer has finished with every message:
    a message counts as handled when the consumer asks for the next one.
    """

    def __init__(self) -> None:
        import asyncio

        self.queue: asyncio.Queue[Any] = asyncio.Queue()

    async def watch(self, *_args: Any, **_kwargs: Any) -> Any:
        while True:
            item = await self.queue.get()
            try:
                yield item
            finally:
                self.queue.task_done()


#: What FakePrimeRobot answers itself; each must exist on the real robot.
_OWN_PRIME_NAMES = (
    "connect", "disconnect", "get_named_shadow", "get_state", "get_household_id",
    "get_serial_number_data", "get_mission_history", "topic_prefix_changed",
    "set_topic_prefix_changed_callback", "watch_named_shadows_updates",
    "watch_mission_timeline", "watch_rejected_commands", "watch_dock_reports",
    "watch_live_map",
)


class FakePrimeRobot:
    """A `roombapy_prime.PrimeRobot` without a network.

    It answers only names the real robot has (`_OWN_PRIME_NAMES`, and
    in `__getattr__` its coroutines, checked against their signatures),
    as `_ReplayRest` does for `PrimeRestClient` and `_ReplayAccount` for
    `CloudAccount`."""

    def __init__(self, blid: str, sku: str, shadows: dict[str, dict[str, Any]]) -> None:
        from roombapy_prime.models import RobotSerialInfo

        self.blid = blid
        self.shadows = shadows
        self.history: Any = []
        #: History reads a recording made, with when it made them: a
        #: request is answered with the newest read at that moment.
        self.answers: list[tuple[float, Any]] = []
        #: The replay's seconds since its start, set by PrimeReplay.
        self.now: Any = lambda: 0.0
        self.serial = RobotSerialInfo(serial_number="SN-REPLAY", sku=sku)
        self.named = _Stream()
        self.timeline = _Stream()
        self._idle = _Stream()
        self.watch_named_shadows_updates = self.named.watch
        self.watch_mission_timeline = self.timeline.watch
        self.watch_rejected_commands = self._idle.watch
        self.watch_dock_reports = self._idle.watch
        self.watch_live_map = self._idle.watch
        from roombapy_prime import PrimeRobot  # noqa: PLC0415

        missing = [name for name in _OWN_PRIME_NAMES if not hasattr(PrimeRobot, name)]
        assert not missing, f"roombapy_prime.PrimeRobot has no {missing}"

    #: The broker never moves this robot's topics in a replay.
    topic_prefix_changed = False

    def set_topic_prefix_changed_callback(self, _callback: Any) -> None:
        return None

    async def connect(self) -> None:
        return None

    async def disconnect(self) -> None:
        return None

    async def get_named_shadow(self, name: str) -> Any:
        return SimpleNamespace(payload={"state": {"reported": self.shadows.get(name, {})}})

    async def get_state(self) -> Any:
        return SimpleNamespace(payload={"state": {"reported": self.shadows.get("classic", {})}})

    async def get_household_id(self) -> str:
        return "household-1"

    async def get_serial_number_data(self) -> Any:
        return self.serial

    async def get_mission_history(self, *args: Any, **kwargs: Any) -> Any:
        """What the robot answered at this moment of the recording: its
        newest read so far, or the history it was set up with. Answered
        by time, not in order: a replay asks when the integration's own
        triggers say so, which need not be when the recording asked."""
        _real_prime_coroutine("get_mission_history").bind(self, *args, **kwargs)
        now = self.now() + HISTORY_READ_LAG_SEC
        for t, payload in self.answers:
            if t <= now:
                self.history = payload
        return self.history

    def __getattr__(self, name: str) -> Any:
        """Everything else the setup reads (parts, favorites, maps,
        schedules, time estimates) has nothing to say in a replay: it is
        answered None and kept in `calls`. Only a coroutine the real
        PrimeRobot has, called as the real one takes it: a stand-in that
        took any name and any argument let a wrong one pass (AGENTS.md,
        rule 11)."""
        if name.startswith("_"):
            raise AttributeError(name)
        real = _real_prime_coroutine(name)
        calls = self.__dict__.setdefault("calls", [])

        async def _answer(*args: Any, **kwargs: Any) -> None:
            real.bind(self, *args, **kwargs)
            calls.append((name, args, kwargs))

        return _answer


def _real_prime_coroutine(name: str, owner: Any = None) -> inspect.Signature:
    """The signature of the coroutine `name` on `owner` (PrimeRobot by
    default), or AttributeError when the real class has none by that
    name."""
    if owner is None:
        from roombapy_prime import PrimeRobot as owner  # noqa: PLC0415, N813
    real = getattr(owner, name, None)
    if real is None or not inspect.iscoroutinefunction(real):
        raise AttributeError(f"roombapy_prime {owner.__name__} has no coroutine {name!r}")
    return inspect.signature(real)


_PRIME_ROBOTS = "roomba_plus_replay_prime_robots"

#: The longest step Home Assistant's clock takes in a replay with timers.
TIMER_STEP_SEC = 15.0

#: A recorded history read is stamped when its answer arrived, a moment
#: after the request: a request is answered with what arrived up to this
#: long after it.
HISTORY_READ_LAG_SEC = 5.0


class _ReplayRest:
    """Stands in for `account.prime_rest()` (4.8-12): a call that names
    a robot's BLID goes to that robot, which answers as the REST client
    would; anything else has nothing to say in a replay."""

    def __init__(self, robots: dict[str, FakePrimeRobot]) -> None:
        self._robots = robots

    def __getattr__(self, name: str) -> Any:
        """Only a coroutine the real PrimeRestClient has, called as the
        real one takes it (AGENTS.md, rule 11)."""
        if name.startswith("_"):
            raise AttributeError(name)
        from roombapy_prime.rest.prime import PrimeRestClient  # noqa: PLC0415

        real = _real_prime_coroutine(name, PrimeRestClient)

        async def call(*args: Any, **kwargs: Any) -> Any:
            real.bind(self, *args, **kwargs)
            robot = self._robots.get(args[0]) if args and isinstance(args[0], str) else None
            if robot is None:
                return None
            return await getattr(robot, name)(*args[1:], **kwargs)

        return call


class _ReplayAccount:
    """Stands in for `cloud_account.async_acquire`: the shared account."""

    def __init__(self, robots: dict[str, FakePrimeRobot]) -> None:
        self.robots = robots
        from roombapy_prime.account import CloudAccount  # noqa: PLC0415

        # Only names the real account has (AGENTS.md, rule 11).
        self.account = MagicMock(spec=CloudAccount)
        self.account.generation.return_value = "prime"

        async def _robot(blid: str, **_kwargs: Any) -> FakePrimeRobot:
            return robots[blid]

        self.account.prime_robot = _robot
        self.account.prime_rest = lambda: _ReplayRest(robots)

    async def __call__(self, *_args: Any, **_kwargs: Any) -> Any:
        return self.account


def _resolved(recording: dict[str, Any], message: dict[str, Any]) -> Any:
    """A history read's payload. A fixture folds a read that repeats an
    earlier one into a pointer to it (tests/fixtures/recordings)."""
    payload = message["payload"]
    if isinstance(payload, dict) and "same_as_message" in payload:
        return recording["messages"][payload["same_as_message"]]["payload"]
    return payload


class PrimeReplay:
    """One Prime robot, set up for real, fed by hand."""

    def __init__(self, hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch,
                 *, blid: str = PRIME_BLID) -> None:
        self.hass = hass
        self.clock = shared_clock(hass)
        #: Where this robot's own seconds start on the shared clock: a
        #: second robot set up later counts from its own start.
        self._start = self.clock.elapsed
        self._monkeypatch = monkeypatch
        self.blid = blid
        self.robot: FakePrimeRobot | None = None
        self.entry: MockConfigEntry | None = None
        self.vacuum_entity_id = ""
        #: Home Assistant's wall clock at the replay's start, once timers run.
        self._timer_start: Any = None

    @property
    def elapsed(self) -> float:
        """Seconds since this robot's replay began."""
        return self.clock.elapsed - self._start

    async def setup(
        self, shadows: dict[str, dict[str, Any]], *, sku: str = "G185020",
        title: str = "Prime", history: Any = None, platforms: tuple[str, ...] = (),
    ) -> MockConfigEntry:
        """`platforms`: entity platforms to set up for real, as in
        `Replay.setup`; the others stay off."""
        mp = self._monkeypatch
        _install_clock(mp, self.clock)
        for fetch in ("async_fetch_help", "async_fetch_catalogue"):
            mp.setattr(parts_catalog, fetch, AsyncMock(return_value={}))
        robot = FakePrimeRobot(self.blid, sku, {k: dict(v) for k, v in shadows.items()})
        robot.history = history or []
        self.robot = robot
        # ONE ACCOUNT FOR EVERY PRIME ROBOT IN THE TEST, as two robots
        # on one iRobot login share one: it hands each entry its own
        # robot by id, so a reload of the first after a second was set
        # up still gets the first robot back.
        robots: dict[str, FakePrimeRobot] = self.hass.data.setdefault(_PRIME_ROBOTS, {})
        robots[self.blid] = robot
        if not isinstance(integration.async_acquire, _ReplayAccount):
            mp.setattr(integration, "async_acquire", _ReplayAccount(robots))
            mp.setattr(integration, "async_release", MagicMock())
        entry = MockConfigEntry(
            domain=DOMAIN, version=25, unique_id=self.blid, title=title,
            data={
                "connection_type": "cloud_only", "blid": self.blid,
                "irobot_username": "user@example.com", "irobot_password": "password",
            },
        )
        entry.add_to_hass(self.hass)
        _only_platforms(self.hass, mp, platforms)
        mp.setattr(self.hass, "http", MagicMock())
        assert await self.hass.config_entries.async_setup(entry.entry_id)
        await self._settle()
        self.vacuum_entity_id = er.async_get(self.hass).async_get_or_create(
            "vacuum", DOMAIN, self.blid, config_entry=entry,
        ).entity_id
        self.entry = entry
        return entry

    async def setup_from(
        self, recording: dict[str, Any], *, sku: str, platforms: tuple[str, ...] = (),
    ) -> MockConfigEntry:
        """Set the robot up as it was when the recording started: its
        shadows, and the wall clock at the recording's start. A recording
        names only the first letter of the SKU; the test gives the rest."""
        assert recording.get("format") == 1 and recording["robot"]["generation"] == "prime"
        assert sku[0].lower() == str(recording["robot"]["sku_prefix"]).lower(), sku
        started = recording.get("started_at")
        if started and self.clock.elapsed == 0.0:
            self.clock.epoch = datetime.fromisoformat(started).timestamp()
        # THE HISTORY THE ROBOT HAD AT THE START: its first read. Set up
        # with none, the first read later in the replay would bring
        # yesterday's missions as new ones.
        reads = [m for m in recording["messages"] if m["source"] == "history"]
        history = _resolved(recording, reads[0]) if reads else None
        return await self.setup(
            recording["initial"]["shadows"], sku=sku, history=history, platforms=platforms)

    async def _settle(self) -> None:
        assert self.robot is not None
        await self.hass.async_block_till_done()
        await self.robot.named.queue.join()
        await self.robot.timeline.queue.join()
        await self.hass.async_block_till_done()

    async def shadow(self, seconds: float, name: str, reported: dict[str, Any]) -> None:
        """Move the clock, then one named shadow update."""
        assert self.robot is not None
        self.clock.move_to(self._start + seconds)
        # The cloud keeps what it pushed: a later read answers with it.
        self.robot.shadows[name] = {**self.robot.shadows.get(name, {}), **reported}
        self.robot.named.queue.put_nowait(SimpleNamespace(
            topic=f"$aws/things/{self.blid}/shadow/name/{name}/update/accepted",
            payload={"state": {"reported": reported}},
        ))
        await self._settle()

    async def timeline(self, seconds: float, payload: dict[str, Any]) -> None:
        """Move the clock, then one mission timeline delta."""
        assert self.robot is not None
        self.clock.move_to(self._start + seconds)
        self.robot.timeline.queue.put_nowait(SimpleNamespace(payload=payload))
        await self._settle()

    async def play(
        self, recording: dict[str, Any], *, freezer: Any = None, start: int = 0,
    ) -> None:
        """A Prime recording, message by message, from message `start` on.
        Each history read is what the robot answers when the integration
        next asks.

        With `freezer` (pytest-freezer), Home Assistant's timers run on
        the recording's time too, in steps of at most TIMER_STEP_SEC: the
        history poll, the grace timers. Without it they stand still, and
        the integration reads the history only when a message makes it."""
        assert recording.get("format") == 1 and recording["robot"]["generation"] == "prime"
        assert self.robot is not None
        # A history read is an answer to a request the integration makes
        # itself, so the answers are lined up before the messages that
        # lead to the requests.
        messages = recording["messages"]
        self.robot.answers = [
            (float(m["t"]), _resolved(recording, m)) for m in messages if m["source"] == "history"
        ]
        self.robot.now = lambda: self.elapsed
        for message in messages[start:]:
            t = float(message["t"])
            if freezer is not None:
                await self.run_timers_until(t, freezer)
            if message["source"] == "shadow":
                await self.shadow(t, message["shadow"], message["reported"])
            elif message["source"] == "timeline":
                await self.timeline(t, message["payload"])

    async def run_timers_until(self, seconds: float, freezer: Any) -> None:
        """Move the clock and Home Assistant's timers together to
        `seconds` after the start, firing what falls due on the way."""
        from datetime import timedelta  # noqa: PLC0415

        from pytest_homeassistant_custom_component.common import (  # noqa: PLC0415
            async_fire_time_changed,
        )

        # The frozen wall clock, not dt_util: the replay clock stands in
        # for dt_util inside the integration (_install_clock), while
        # Home Assistant's timers run on the frozen one.
        if self._timer_start is None:
            self._timer_start = datetime.now(UTC) - timedelta(seconds=self.elapsed)
        while self.elapsed < seconds:
            step = min(self.elapsed + TIMER_STEP_SEC, seconds)
            self.clock.move_to(self._start + step)
            moment = self._timer_start + timedelta(seconds=step)
            freezer.move_to(moment)
            _in_a_fixed_order(self.hass)
            async_fire_time_changed(self.hass, moment)
            await self._settle()

    async def unload(self) -> None:
        assert self.entry is not None
        assert await self.hass.config_entries.async_unload(self.entry.entry_id)
        await self.hass.async_block_till_done()
