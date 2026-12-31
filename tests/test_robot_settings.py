"""How the robot is set to clean."""

import pytest
from hypothesis import given, strategies as st

from custom_components.roomba_plus.robot_settings import (
    Passes,
    RobotSettings,
    Suction,
    passes_sent,
    suction_sent,
)


@pytest.mark.parametrize("passes", Passes)
def test_the_passes_sent_are_read_back(passes):
    assert RobotSettings.of(passes_sent(passes)).passes is passes


@pytest.mark.parametrize("suction", Suction)
def test_the_suction_sent_is_read_back(suction):
    assert RobotSettings.of(suction_sent(suction)).suction is suction


@pytest.mark.parametrize(("state", "passes"), [
    ({}, None),
    ({"noAutoPasses": None, "twoPass": True}, None),
    ({"noAutoPasses": True}, None),
    ({"noAutoPasses": False}, Passes.AUTO),
    # Two passes stay stored while the robot decides.
    ({"noAutoPasses": False, "twoPass": True}, Passes.AUTO),
])
def test_what_the_robot_does_not_say_is_no_answer(state, passes):
    assert RobotSettings.of(state).passes is passes


@pytest.mark.parametrize(("state", "suction"), [
    ({}, None),
    ({"vacHigh": True}, None),
    ({"carpetBoost": False}, None),
    ({"carpetBoost": True}, Suction.AUTOMATIC),
])
def test_half_an_answer_about_suction(state, suction):
    assert RobotSettings.of(state).suction is suction


@given(st.none() | st.text(max_size=3) | st.dictionaries(
    st.sampled_from(["noAutoPasses", "twoPass", "carpetBoost", "vacHigh", "schedHold", "rankOverlap"]),
    st.none() | st.booleans() | st.integers() | st.text(max_size=3) | st.lists(st.none(), max_size=1),
))
def test_whatever_the_robot_sends_is_read(state):
    settings = RobotSettings.of(state)
    assert settings.passes is None or settings.passes in Passes
    assert settings.suction is None or settings.suction in Suction
