"""The errors caught by name, and the log of any other."""
from __future__ import annotations

import logging

import pytest
from homeassistant.exceptions import HomeAssistantError
from roombapy_prime import AuthError, RestError

from custom_components.roomba_plus import expected_errors as ee

_LOG = logging.getLogger("custom_components.roomba_plus.test_expected_errors")


@pytest.fixture(autouse=True)
def _nothing_logged_yet(monkeypatch):
    monkeypatch.setattr(ee, "_logged", set())


def _fail(logger, message, *args):
    try:
        raise KeyError("ours")
    except KeyError:
        ee.log_unexpected(logger, message, *args)


def test_the_first_time_is_an_error_with_its_traceback(caplog):
    caplog.set_level(logging.DEBUG)
    _fail(_LOG, "part %s failed", "a")
    _fail(_LOG, "part %s failed", "b")
    _fail(_LOG, "something else failed")
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [
        ("ERROR", "part a failed"), ("DEBUG", "part b failed"), ("ERROR", "something else failed"),
    ]
    assert all(r.exc_info[0] is KeyError for r in caplog.records)


def test_an_adapter_counts_as_its_logger(caplog):
    caplog.set_level(logging.DEBUG)
    _fail(_LOG, "failed")
    _fail(logging.LoggerAdapter(_LOG, {}), "failed")
    assert [r.levelname for r in caplog.records] == ["ERROR", "DEBUG"]


@pytest.mark.parametrize("error", [AuthError("x"), RestError("x"), TimeoutError()])
def test_a_cloud_call_that_fails_is_expected(error):
    assert isinstance(error, ee.CLOUD_ERRORS)
    assert not isinstance(error, ee.FORM_ERRORS)


def test_a_mistake_is_neither_a_cloud_nor_a_store_error():
    for error in (AttributeError(), TypeError(), KeyError(), ValueError()):
        assert not isinstance(error, (*ee.CLOUD_ERRORS, *ee.STORE_ERRORS))
    assert isinstance(HomeAssistantError(), ee.RESTORE_ERRORS)
