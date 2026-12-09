"""Tests for mission_flow.py: who hears of a mission's start and end."""

from __future__ import annotations

import logging

from custom_components.roomba_plus.mission_flow import MissionEnded, MissionFlow, MissionStarted

STARTED = MissionStarted(
    start_ts=1796730000, initiator="rmtApp", scope="rooms", rooms=("Kitchen",), mission_number=7,
)
ENDED = MissionEnded(start_ts=1796730000, phase="charge", result_override=None)


def test_every_listener_hears_each_decision_in_order():
    flow = MissionFlow()
    first, second = [], []
    flow.add_listener(first.append)
    flow.add_listener(second.append)
    flow.announce(STARTED)
    flow.announce(ENDED)
    assert first == second == [STARTED, ENDED]


def test_a_removed_listener_hears_nothing_more():
    flow = MissionFlow()
    heard = []
    remove = flow.add_listener(heard.append)
    flow.announce(STARTED)
    remove()
    remove()
    flow.announce(ENDED)
    assert heard == [STARTED]


def test_a_failing_listener_does_not_silence_the_others(caplog):
    """The mission's own bookkeeping must not depend on a listener."""
    flow = MissionFlow()
    heard = []

    def _fails(_event):
        raise RuntimeError("listener")

    flow.add_listener(_fails)
    flow.add_listener(heard.append)
    with caplog.at_level(logging.ERROR):
        flow.announce(ENDED)
    assert heard == [ENDED]
    assert "MissionEnded" in caplog.text


def test_in_mission_follows_the_state():
    flow = MissionFlow()
    assert flow.in_mission is False
    flow.state.had_cleaning_phase = True
    assert flow.in_mission is True
