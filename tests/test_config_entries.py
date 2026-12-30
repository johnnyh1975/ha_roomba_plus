"""The entry and the runtime data the tests hand to the code."""

from __future__ import annotations

import inspect
from unittest.mock import MagicMock

import pytest

from custom_components.roomba_plus.mission_store import MissionStore
from tests.config_entries import make_entry
from tests.runtime_data import class_of_field, let_robot_report, prime_data, runtime_data, set_cloud


def test_an_entry_has_the_real_names_and_a_fresh_robot():
    entry = make_entry(options={"a": 1})
    assert entry.options == {"a": 1}
    assert entry.runtime_data.mission_store is None
    with pytest.raises(AttributeError):
        _ = entry.hass
    with pytest.raises(AttributeError):
        entry.runtime_data.has_cloud = True


def test_a_store_answers_only_what_the_real_one_does():
    data = runtime_data(mission_store=MagicMock())
    assert class_of_field("mission_store") is MissionStore
    with pytest.raises(AttributeError):
        _ = data.mission_store.no_such_name
    with pytest.raises(TypeError):
        data.mission_store.find_by_id()
    pending = data.mission_store.async_save(MagicMock(), "e1")
    assert inspect.iscoroutine(pending)
    pending.close()


def test_what_a_test_gave_a_store_stays():
    store = MagicMock()
    store.async_save = given = lambda *_a: "mine"
    assert runtime_data(mission_store=store).mission_store.async_save is given


def test_the_robot_and_the_cloud_of_the_data():
    data = runtime_data()
    let_robot_report(data, {"bin": {"full": True}})
    assert data.roomba_reported_state() == {"bin": {"full": True}}
    for on in (True, False):
        set_cloud(data, on)
        assert data.has_cloud is on
    assert prime_data().prime_status_coordinator is not None
