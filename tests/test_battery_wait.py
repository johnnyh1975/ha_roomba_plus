"""A start that waits until the battery covers its rooms (C11).

The rule is @msva17's: a J9+ and a Braava jet m6 taking turns room by
room, each started only once its battery covers the room, with a reserve
and a margin on what the room used before. The figures below are from
his recordings (tests/fixtures/recordings/classic_j9_rooms_one_by_one_*).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock

import pytest
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
)

from custom_components.roomba_plus.battery_wait import (
    CHECK_EVERY,
    BatteryWait,
    Room,
    needed_battery,
    robot_rate,
    room_use,
)
from custom_components.roomba_plus.const import (
    DOMAIN,
    EVENT_START_TIMEOUT,
    EVENT_START_WAITING,
)
from tests.mission_records import record_of, records_of
from tests.runtime_data import runtime_data


def _mission(rooms: list[str] | None, minutes: float, used: float, **extra: Any) -> dict[str, Any]:
    record = {
        "scope": "rooms" if rooms else "whole_home",
        "zones": rooms or [],
        "duration_min": minutes,
        "battery_used_pct": used,
        "battery_recharged": False,
        "recharge_min": None,
        "skipped_rooms": [],
        "result": "completed",
    }
    record.update(extra)
    return record_of(record)


#: msva17's J9+, room by room (minutes, battery used), oldest first.
J9 = [
    _mission(["Room 1"], 37, 25),
    _mission(["Room 3"], 48, 37),
    _mission(["Room 4"], 45, 24),
    _mission(["Room 25", "Room 26"], 39, 19),
]


def _no_estimate(_room: Room) -> float | None:
    return None


def R(name: str, region_id: str | None = None) -> Room:  # noqa: N802
    return Room(region_id, name)


class TestWhatARoomNeeds:
    def test_a_room_needs_what_it_used_with_reserve_and_margin(self):
        """Room 3 used 37 %: 15 + 37 × 1.15 = 57.55, so 58 %."""
        assert needed_battery(J9, [R("Room 3")], _no_estimate) == 58

    def test_the_name_is_matched_whatever_its_case(self):
        assert needed_battery(J9, [R("room 3")], _no_estimate) == 58

    def test_rooms_add_up(self):
        """Room 1 (25 %) and Room 4 (24 %): 15 + 49 × 1.15 = 71.35, so 72 %:
        rounded up, never to the nearest."""
        assert needed_battery(J9, [R("Room 1"), R("Room 4")], _no_estimate) == 72

    def test_the_last_missions_count_by_their_median(self):
        records = [_mission(["Hall"], 20, used) for used in (90, 10, 12, 14, 11, 13)]
        # The oldest (90) is past the last five; the median of the rest is 12.
        assert room_use(records, R("Hall")) == 12

    @pytest.mark.parametrize("spoilt", [
        {"skipped_rooms": ["Hall"]},
        {"result": "cancelled"},
        {"duration_min": 2},
    ])
    def test_a_mission_that_says_little_is_left_out(self, spoilt):
        records = [_mission(["Hall"], 20, 10), _mission(["Hall"], 20, 60, **spoilt)]
        assert room_use(records, R("Hall")) == 10

    def test_a_room_that_needs_a_recharge_is_learned_from_its_legs(self):
        """4.9.0rc4: a recharged mission has a figure when its legs could
        be added up (mission_battery). @msva17's Wyatt Bedroom never had
        one, and `auto` kept asking 43 % from the robot's rate; its legs
        add up to 33: 15 + 33 × 1.15 = 52.95, so 53 %. Its minutes hold
        the charge, so the use per minute leaves it out."""
        recharged = _mission(["Room 0"], 130, 33, battery_recharged=True, recharge_min=47)
        assert needed_battery([recharged], [R("Room 0")], _no_estimate) == 53
        assert robot_rate([recharged]) is None

    def test_a_room_of_a_several_room_mission_is_not_read_as_alone(self):
        """Room 25 was only cleaned with Room 26: the robot's rate times the
        room's estimate stands in for it."""
        rate = robot_rate(J9)
        assert rate == pytest.approx(105 / 169)
        # 15 + 60 min × 0.621 %/min × 1.15 = 57.9
        assert needed_battery(J9, [R("Room 25")], lambda room: 60.0) == 58

    def test_without_its_own_missions_or_an_estimate_a_room_is_unknown(self):
        assert needed_battery(J9, [R("Room 25")], _no_estimate) is None
        assert needed_battery(records_of([]), [R("Room 1")], lambda room: 30.0) is None

    def test_a_prime_room_is_found_by_its_region(self):
        """Prime records list region ids, not names (review, B2)."""
        prime = [
            replace(_mission(None, 30, 20), scope="rooms", requested_region_ids=["7"]),
            replace(_mission(None, 30, 60), scope="rooms", requested_region_ids=["7", "8"]),
        ]
        assert room_use(prime, R("Flur", "7")) == 20
        assert room_use(prime, R("Flur", "8")) is None

    def test_a_spot_clean_is_no_whole_home(self):
        records = [_mission(None, 90, 60), _mission(None, 5, 4)]
        assert needed_battery(records, None, _no_estimate) == 84

    def test_the_whole_home_needs_what_it_used(self):
        records = [*J9, _mission(None, 90, 60)]
        # 15 + 60 × 1.15 = 84.
        assert needed_battery(records, None, _no_estimate) == 84
        assert needed_battery(J9, None, _no_estimate) is None

    def test_it_is_held_between_floor_and_ceiling(self):
        assert needed_battery([_mission(["Hall"], 5, 3)], [R("Hall")], _no_estimate) == 30
        assert needed_battery([_mission(["Hall"], 90, 95)], [R("Hall")], _no_estimate) == 95


def _reported(battery: int, cycle: str = "none", phase: str = "charge") -> dict[str, Any]:
    return {"batPct": battery, "cleanMissionStatus": {"cycle": cycle, "phase": phase}}


class _Robot:
    """The robot's reported state, changed by the test."""

    def __init__(self, battery: int, **status: str) -> None:
        self.master_state = {"state": {"reported": _reported(battery, **status)}}

    def set(self, battery: int, **status: str) -> None:
        self.master_state["state"]["reported"] = _reported(battery, **status)


async def _wait(hass: Any, robot: _Robot) -> tuple[BatteryWait, MockConfigEntry]:
    entry = MockConfigEntry(domain=DOMAIN, title="J9", entry_id="E1")
    entry.add_to_hass(hass)
    entry.runtime_data = runtime_data(roomba=robot, blid="BLID1")
    return BatteryWait(hass, entry), entry


async def _tick(hass: Any, freezer: Any, delta: timedelta = CHECK_EVERY) -> None:
    freezer.tick(delta)
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


class TestTheStartWaits:
    @pytest.mark.asyncio
    async def test_enough_battery_starts_at_once(self, hass):
        wait, _ = await _wait(hass, _Robot(80))
        start = AsyncMock()
        assert await wait.async_start_when_charged(51, 120, "start", ["Room 3"], start) is True
        start.assert_awaited_once()
        assert not wait.waiting

    @pytest.mark.asyncio
    async def test_it_starts_once_the_battery_is_up(self, hass, freezer):
        robot = _Robot(40)
        wait, _ = await _wait(hass, robot)
        waiting = async_capture_events(hass, EVENT_START_WAITING)
        start = AsyncMock()
        assert await wait.async_start_when_charged(51, 120, "start", ["Room 3"], start) is False
        assert wait.waiting and waiting[0].data["needed_battery"] == 51
        assert waiting[0].data["battery"] == 40
        await _tick(hass, freezer)
        start.assert_not_awaited()
        robot.set(51)
        await _tick(hass, freezer)
        start.assert_awaited_once()
        assert not wait.waiting

    @pytest.mark.asyncio
    async def test_a_report_is_carried_forward(self, hass, freezer):
        """@msva17's room 0 (#286): reported 42 %, then ten minutes of the
        rooms before it; its next report said 33. A start that needs 40
        waits."""
        import time

        from custom_components.roomba_plus.battery_estimate import BatteryClock

        clock = BatteryClock()
        now = time.time()
        for minutes_ago, level in ((34, 44), (22, 43), (10, 42)):
            clock.note(now - minutes_ago * 60, level=level, phase="run")
        robot = _Robot(42)
        wait, entry = await _wait(hass, robot)
        entry.runtime_data.battery_clock = clock
        start = AsyncMock()

        assert await wait.async_start_when_charged(40, 120, "start", ["Room 0"], start) is False
        assert wait.battery() == 32
        start.assert_not_awaited()
        wait.cancel()

    @pytest.mark.asyncio
    async def test_it_waits_for_the_robot_to_be_ready(self, hass, freezer):
        """After a mission a Smart Map robot is still saving its map
        (C10): with *Ready for a new mission* off, a full battery waits."""
        robot = _Robot(90)
        wait, _ = await _wait(hass, robot)
        entity_id = er.async_get(hass).async_get_or_create(
            "binary_sensor", DOMAIN, "roomba_plus_BLID1_ready_for_mission",
        ).entity_id
        hass.states.async_set(entity_id, "off", {"waiting_for": "map"})
        start = AsyncMock()
        assert await wait.async_start_when_charged(51, 120, "start", None, start) is False
        hass.states.async_set(entity_id, "on")
        await _tick(hass, freezer)
        start.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_it_says_it_waits_for_the_robot_and_starts_when_it_is_ready(self, hass):
        """#286 (@msva17): after each room `waiting_for` said `battery`
        with 61 % against 32 needed, and the start went at the next 30-s
        check after the robot was ready."""
        robot = _Robot(90)
        wait, _ = await _wait(hass, robot)
        entity_id = er.async_get(hass).async_get_or_create(
            "binary_sensor", DOMAIN, "roomba_plus_BLID1_ready_for_mission",
        ).entity_id
        hass.states.async_set(entity_id, "off", {"waiting_for": "map"})
        start = AsyncMock()
        assert await wait.async_start_when_charged(51, 120, "start", None, start) is False
        assert wait.as_attribute()["waiting_for"] == "ready"

        hass.states.async_set(entity_id, "on")       # no tick of the clock
        await hass.async_block_till_done()

        start.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_short_of_battery_it_says_so(self, hass, freezer):
        from homeassistant.helpers.dispatcher import async_dispatcher_connect

        from custom_components.roomba_plus.battery_wait import SIGNAL_WAITING_START

        robot = _Robot(40)
        wait, _ = await _wait(hass, robot)
        changes = []
        async_dispatcher_connect(hass, SIGNAL_WAITING_START.format("E1"), lambda: changes.append(1))
        await wait.async_start_when_charged(51, 120, "start", None, AsyncMock())
        assert wait.as_attribute()["waiting_for"] == "battery"

        robot.set(60, cycle="clean", phase="run")    # charged, but a mission runs
        await _tick(hass, freezer)

        assert wait.as_attribute()["waiting_for"] == "ready"
        assert len(changes) == 2                     # the vacuum is told of the change
        wait.cancel()

    @pytest.mark.asyncio
    async def test_a_robot_in_a_room_starts_from_there(self, hass):
        """Off its dock *Ready for a new mission* waits for the dock; with
        enough battery the start goes anyway, as without min_battery and
        as on Prime (review, S1)."""
        wait, _ = await _wait(hass, _Robot(90, phase="stop"))
        entity_id = er.async_get(hass).async_get_or_create(
            "binary_sensor", DOMAIN, "roomba_plus_BLID1_ready_for_mission",
        ).entity_id
        hass.states.async_set(entity_id, "off", {"waiting_for": "dock"})
        start = AsyncMock()
        assert await wait.async_start_when_charged(51, 120, "start", None, start) is True
        start.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_after_the_longest_wait_it_starts_anyway(self, hass, freezer):
        wait, _ = await _wait(hass, _Robot(40))
        given_up = async_capture_events(hass, EVENT_START_TIMEOUT)
        start = AsyncMock()
        await wait.async_start_when_charged(51, 10, "start", None, start)
        await _tick(hass, freezer, timedelta(minutes=9))
        start.assert_not_awaited()
        await _tick(hass, freezer, timedelta(minutes=1, seconds=30))
        start.assert_awaited_once()
        assert not given_up

    @pytest.mark.asyncio
    async def test_after_the_longest_wait_it_gives_up_if_asked(self, hass, freezer):
        wait, _ = await _wait(hass, _Robot(40))
        given_up = async_capture_events(hass, EVENT_START_TIMEOUT)
        start = AsyncMock()
        await wait.async_start_when_charged(51, 10, "cancel", None, start)
        await _tick(hass, freezer, timedelta(minutes=10, seconds=30))
        start.assert_not_awaited()
        assert given_up[0].data["needed_battery"] == 51
        assert given_up[0].data["battery"] == 40
        assert given_up[0].data["reason"] == "max_wait"
        assert not wait.waiting

    @pytest.mark.asyncio
    async def test_a_mission_started_otherwise_drops_it(self, hass, freezer):
        robot = _Robot(40)
        wait, _ = await _wait(hass, robot)
        given_up = async_capture_events(hass, EVENT_START_TIMEOUT)
        start = AsyncMock()
        await wait.async_start_when_charged(51, 120, "start", None, start)
        await _tick(hass, freezer, timedelta(minutes=2))
        robot.set(60, cycle="clean", phase="run")
        await _tick(hass, freezer)
        assert not wait.waiting
        assert given_up[0].data["reason"] == "mission_started"
        robot.set(90)
        await _tick(hass, freezer)
        start.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_mission_running_when_asked_is_waited_out(self, hass, freezer):
        """Asked during the J9's mission, for the next room: that mission
        ends, the robot charges, then the start goes."""
        robot = _Robot(60, cycle="clean", phase="run")
        wait, _ = await _wait(hass, robot)
        start = AsyncMock()
        await wait.async_start_when_charged(51, 120, "start", None, start)
        await _tick(hass, freezer)
        assert wait.waiting
        robot.set(35)
        await _tick(hass, freezer)
        robot.set(55)
        await _tick(hass, freezer)
        start.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_mission_running_when_asked_is_waited_out_past_the_grace(
        self, hass, freezer,
    ):
        """The mission was running when the start was asked: it is never
        one started some other way, also when the first look at it comes
        after the 90 s in which a start just sent is still forgiven."""
        robot = _Robot(60, cycle="clean", phase="run")
        wait, _ = await _wait(hass, robot)
        start = AsyncMock()
        await wait.async_start_when_charged(51, 120, "start", None, start)
        await _tick(hass, freezer, timedelta(seconds=120))
        assert wait.waiting
        start.assert_not_awaited()
        wait.cancel()

    @pytest.mark.asyncio
    async def test_a_mission_sent_just_before_is_waited_out(self, hass, freezer):
        """`clean_room A`, then `clean_room B` with min_battery: A returns
        before the robot reports its mission, so B saw the robot idle.
        A's mission is waited out, not taken for one started some other
        way (review, S2)."""
        robot = _Robot(40)
        wait, _ = await _wait(hass, robot)
        start = AsyncMock()
        await wait.async_start_when_charged(51, 120, "start", None, start)
        robot.set(40, cycle="clean", phase="run")
        await _tick(hass, freezer)
        assert wait.waiting
        robot.set(30)
        await _tick(hass, freezer)
        robot.set(60)
        await _tick(hass, freezer)
        start.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_the_time_running_out_during_a_mission_starts_nothing(self, hass, freezer):
        robot = _Robot(60, cycle="clean", phase="run")
        wait, _ = await _wait(hass, robot)
        given_up = async_capture_events(hass, EVENT_START_TIMEOUT)
        start = AsyncMock()
        await wait.async_start_when_charged(51, 1, "start", None, start)
        await _tick(hass, freezer, timedelta(minutes=1, seconds=30))
        start.assert_not_awaited()
        assert given_up and not wait.waiting

    @pytest.mark.asyncio
    async def test_a_newer_start_replaces_the_waiting_one(self, hass, freezer):
        robot = _Robot(40)
        wait, _ = await _wait(hass, robot)
        first, second = AsyncMock(), AsyncMock()
        await wait.async_start_when_charged(51, 120, "start", ["Room 3"], first)
        await wait.async_start_when_charged(45, 120, "start", ["Room 1"], second)
        assert wait.needed == 45 and wait.rooms == ["Room 1"]
        robot.set(60)
        await _tick(hass, freezer)
        first.assert_not_awaited()
        second.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_failing_start_reaches_the_log_and_the_bus(self, hass, freezer, caplog):
        robot = _Robot(40)
        wait, _ = await _wait(hass, robot)
        given_up = async_capture_events(hass, EVENT_START_TIMEOUT)
        await wait.async_start_when_charged(
            51, 120, "start", None, AsyncMock(side_effect=RuntimeError("unreachable")),
        )
        robot.set(60)
        await _tick(hass, freezer)
        assert "the start that waited for the battery failed: unreachable" in caplog.text
        assert given_up[0].data["reason"] == "start_failed"
        assert given_up[0].data["needed_battery"] == 51

    @pytest.mark.asyncio
    async def test_cancel_stops_the_wait(self, hass, freezer):
        robot = _Robot(40)
        wait, _ = await _wait(hass, robot)
        start = AsyncMock()
        await wait.async_start_when_charged(51, 120, "start", None, start)
        wait.cancel()
        assert not wait.waiting
        robot.set(90)
        await _tick(hass, freezer)
        start.assert_not_awaited()


class TestTheWaitingStartIsShown:
    """Card I34: the event alone could not say that a start had gone
    ahead, and after a restart it showed a start that was gone. The
    vacuum's `waiting_start` follows the start itself."""

    @pytest.mark.asyncio
    async def test_it_is_shown_while_it_waits_and_gone_once_it_starts(self, hass, freezer):
        from homeassistant.helpers.dispatcher import async_dispatcher_connect

        from custom_components.roomba_plus.battery_wait import SIGNAL_WAITING_START

        robot = _Robot(40)
        wait, entry = await _wait(hass, robot)
        told: list[bool] = []

        @callback
        def _told() -> None:
            told.append(wait.waiting)

        async_dispatcher_connect(hass, SIGNAL_WAITING_START.format(entry.entry_id), _told)
        await wait.async_start_when_charged(51, 120, "start", ["Room 3"], AsyncMock())
        shown = wait.as_attribute()
        assert shown is not None
        assert (shown["waiting_for"], shown["needed_battery"], shown["rooms"]) == (
            "battery", 51, ["Room 3"],
        )
        assert shown["since"] < shown["until"]

        robot.set(60)
        await _tick(hass, freezer)
        assert wait.as_attribute() is None
        assert told == [True, False]

    @pytest.mark.asyncio
    async def test_cancel_drops_it_and_says_so(self, hass, freezer):
        robot = _Robot(40)
        wait, _ = await _wait(hass, robot)
        given_up = async_capture_events(hass, EVENT_START_TIMEOUT)
        start = AsyncMock()
        await wait.async_start_when_charged(51, 120, "start", None, start)

        assert wait.cancel_by_request() is True
        assert wait.cancel_by_request() is False

        assert [e.data["reason"] for e in given_up] == ["cancelled"]
        robot.set(90)
        await _tick(hass, freezer)
        start.assert_not_awaited()

    def test_the_vacuum_shows_the_battery_first_then_the_blocking_sensors(self):
        from types import SimpleNamespace

        from custom_components.roomba_plus.battery_wait import waiting_start

        blocking = SimpleNamespace(
            queued_since="2026-12-11T10:00:00+01:00", timeout_at="2026-12-11T10:30:00+01:00",
            queued_rooms=["Hall"], is_queued=False,
        )
        battery = SimpleNamespace(as_attribute=lambda: {"waiting_for": "battery"})
        idle = SimpleNamespace(as_attribute=lambda: None)

        def entry(wait, blocked):
            return SimpleNamespace(runtime_data=runtime_data(
                battery_wait=wait, blocking_manager=blocked,
            ))

        assert waiting_start(entry(battery, blocking)) == {"waiting_for": "battery"}
        # Queued, though the manager does not call itself queued yet: it
        # tells before its listeners are in place.
        assert waiting_start(entry(idle, blocking)) == {
            "waiting_for": "blocking_sensors", "needed_battery": None, "rooms": ["Hall"],
            "since": "2026-12-11T10:00:00+01:00", "until": "2026-12-11T10:30:00+01:00",
        }
        assert waiting_start(entry(None, SimpleNamespace(queued_since=None))) is None
        assert waiting_start(entry(None, None)) is None


# ── Properties (Hypothesis; "ci" 200 examples, "nightly" 20 000) ────────

from hypothesis import assume, given, strategies as st  # noqa: E402

from custom_components.roomba_plus.battery_wait import (  # noqa: E402
    CEILING_PCT,
    FLOOR_PCT,
    Room,
    needed_battery,
)

_ROOMS = (Room("1", "Kitchen"), Room("2", "Hall"), Room("3", "Office"))


@st.composite
def _record(draw):
    """A mission record as needed_battery reads it: usable or not, one
    room, several, or the whole home."""
    scope = draw(st.sampled_from(("rooms", "whole_home", "spot")))
    record = {
        "scope": scope,
        "battery_used_pct": draw(st.one_of(st.none(), st.integers(-5, 100), st.floats(0, 100))),
        "duration_min": draw(st.one_of(st.none(), st.integers(0, 240), st.floats(0, 240))),
        "result": draw(st.sampled_from(("completed", "stuck_and_resumed", "cancelled"))),
    }
    if draw(st.booleans()):
        record["battery_recharged"] = draw(st.booleans())
    if scope == "rooms":
        rooms = draw(st.lists(st.sampled_from(_ROOMS), min_size=1, max_size=2, unique=True))
        if draw(st.booleans()):
            record["requested_region_ids"] = [r.region_id for r in rooms]
        else:
            record["zones"] = [r.name for r in rooms]
    return record_of(record)


_records = st.lists(_record(), max_size=25)
_estimate = st.one_of(st.none(), st.floats(0, 120, allow_nan=False))


# needed_battery over any mission history.
@given(records=_records, rooms=st.one_of(st.none(), st.lists(st.sampled_from(_ROOMS), unique=True)),
       minutes=_estimate)
def test_a_need_is_a_whole_percent_between_floor_and_ceiling(records, rooms, minutes):
    need = needed_battery(records, rooms, lambda _room: minutes)

    assert need is None or (isinstance(need, int) and FLOOR_PCT <= need <= CEILING_PCT)

@given(records=_records, rooms=st.lists(st.sampled_from(_ROOMS), min_size=1, unique=True),
       extra=st.sampled_from(_ROOMS), minutes=_estimate)
def test_one_more_room_never_needs_less(records, rooms, extra, minutes):
    assume(extra not in rooms)
    estimate = lambda _room: minutes  # noqa: E731

    fewer = needed_battery(records, rooms, estimate)
    more = needed_battery(records, [*rooms, extra], estimate)

    assert fewer is None or more is None or more >= fewer

@given(records=_records, rooms=st.lists(st.sampled_from(_ROOMS), min_size=1, unique=True))
def test_unusable_missions_change_nothing(records, rooms):
    """A mission that recharged, was cancelled or was too short is
    not read: adding one leaves the answer as it was."""
    noise = record_of({"scope": "rooms", "zones": [rooms[0].name], "battery_used_pct": 90,
             "duration_min": 60, "result": "cancelled"})
    estimate = lambda _room: 10.0  # noqa: E731

    assert needed_battery([*records, noise], rooms, estimate) == \
        needed_battery(records, rooms, estimate)
