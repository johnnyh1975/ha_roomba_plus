"""log_ring.py: the last log lines in the diagnostics download (L14, 4.9.2)."""
from __future__ import annotations

import json
import logging
from typing import Any

import pytest
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.roomba_plus import log_ring
from custom_components.roomba_plus.diagnostics import async_get_config_entry_diagnostics
from custom_components.roomba_plus.log_ring import MAX_LINES, MAX_PROBLEMS, LogRing

BLID = "0123456789ABCDEF"
OURS = "custom_components.roomba_plus.image"


@pytest.fixture
def ring():
    ring = LogRing()
    root = logging.getLogger()
    root.addHandler(ring)
    yield ring
    root.removeHandler(ring)


def _entry(hass: Any) -> MockConfigEntry:
    entry = MockConfigEntry(domain="roomba_plus", version=25, data={
        "blid": BLID, "host": "robbie.lan", "password": "hunter2",
        "irobot_username": "user@example.com", "irobot_password": "correct horse",
    })
    entry.add_to_hass(hass)
    return entry


def test_the_libraries_and_their_children_and_nobody_else(hass, ring):
    logging.getLogger(OURS).warning("ours")
    logging.getLogger("roombapy").warning("the library's")
    logging.getLogger("paho.mqtt").warning("another one's")
    logging.getLogger("homeassistant.components.sun").error("somebody else's")
    lines = ring.report(hass)["lines"]
    assert [line.rsplit("] ", 1)[1] for line in lines] == ["ours", "the library's"]


def test_an_error_of_ours_that_home_assistant_logs_counts(hass, ring):
    """An entity whose update raises is logged by Home Assistant."""
    try:
        exec(compile("1/0", "/config/custom_components/roomba_plus/sensor.py", "exec"))  # noqa: S102
    except ZeroDivisionError:
        logging.getLogger("homeassistant.helpers.entity").exception("Update failed")
    (problem,) = ring.report(hass)["problems"]
    assert "ZeroDivisionError" in problem["line"]


def test_a_repeating_warning_does_not_push_the_first_error_out(hass, ring):
    log = logging.getLogger(OURS)
    log.error("the cause")
    for n in range(MAX_LINES + 10):
        log.warning("not reachable, try %d", n)
    report = ring.report(hass)
    assert len(report["lines"]) == MAX_LINES
    assert [(p["count"], p["line"].rsplit("] ", 1)[1]) for p in report["problems"]] == [
        (1, "the cause"), (MAX_LINES + 10, f"not reachable, try {MAX_LINES + 9}")]


def test_the_oldest_of_many_problems_goes(hass, ring):
    for n in range(MAX_PROBLEMS + 1):
        logging.getLogger(OURS).warning(f"kind {n}")
    problems = ring.report(hass)["problems"]
    assert len(problems) == MAX_PROBLEMS
    assert problems[0]["line"].endswith("kind 1")


def test_the_level_is_left_alone_and_said(hass, ring):
    log = logging.getLogger("custom_components.roomba_plus")
    before = log.level
    try:
        log.setLevel(logging.WARNING)
        logging.getLogger(OURS).info("not logged")
        report = ring.report(hass)
        assert report["lines"] == []
        assert report["levels"]["custom_components.roomba_plus"] == "WARNING"
        assert log.level == logging.WARNING
    finally:
        log.setLevel(before)


def test_a_record_that_cannot_be_formatted_raises_nothing(ring, monkeypatch):
    monkeypatch.setattr(logging, "raiseExceptions", False)
    logging.getLogger(OURS).warning("%d", "not a number")


@pytest.mark.asyncio
async def test_the_download_has_them_redacted_even_after_a_failed_setup(
    hass, enable_custom_integrations,
):
    """Every value of the entry, whatever it looks like, and for one
    whose setup failed, where the log is what says why."""
    entry = _entry(hass)
    assert await async_setup_component(hass, "homeassistant", {})
    log_ring.async_install()
    log_ring.async_install()
    root = logging.getLogger()
    try:
        assert root.handlers.count(log_ring._RING) == 1
        logging.getLogger(OURS).warning(
            "robbie.lan 192.0.2.7 %s refused hunter2 for user@example.com / correct horse", BLID)
        diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    finally:
        root.removeHandler(log_ring._RING)
    assert diagnostics["setup"] == "not set up"
    text = str(diagnostics["recent_log"])
    assert "refused" in text
    for secret in ("robbie.lan", "192.0.2.7", BLID, "hunter2", "user@example.com", "correct horse"):
        assert secret not in text


def test_a_value_is_known_in_a_url_and_in_a_printed_dict(hass, ring):
    """Review of 4.9.2: `user%40example.com` stayed, and a password with
    quotes, as Python and JSON print it."""
    password = "pa'ss\"w\\rd"
    entry = _entry(hass)
    hass.config_entries.async_update_entry(
        entry, data={**entry.data, "password": password, "irobot_password": "a b&c/d"})
    logging.getLogger(OURS).warning(
        "%r %s https://x/?email=user%%40example.com&p=a+b%%26c%%2Fd&q=a%%20b%%26c%%2Fd other%%40example.org",
        {"m": password}, json.dumps({"m": password}))
    line = ring.report(hass)["lines"][-1]
    assert "https://x/?email=" in line
    for left in ("example", "w\\", "ss", "b%26c"):
        assert left not in line, line
