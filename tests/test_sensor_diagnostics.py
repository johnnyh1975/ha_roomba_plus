"""Firmware version and the button for resetting the diagnostics
(`sensor_diagnostics.py`)."""

from tests.config_entries import make_entry
from tests.conftest import hass_mock
from tests.entities import built
from unittest.mock import MagicMock

from custom_components.roomba_plus.sensor_diagnostics import (
    RoombaResetDiagnosticsSensor,
)

from unittest.mock import AsyncMock
import pytest
from tests.clients import classic_client




def _make_reset_diagnostics_sensor(vacuum_state: dict):
    """Return a RoombaResetDiagnosticsSensor with the given vacuum_state."""
    from custom_components.roomba_plus.sensor import RoombaResetDiagnosticsSensor
    roomba = classic_client()
    roomba.master_state = {"state": {"reported": vacuum_state}}
    sensor = built(RoombaResetDiagnosticsSensor)
    sensor._roomba = roomba
    sensor._blid = "test_blid"
    sensor.vacuum_state = vacuum_state
    sensor._attr_unique_id = "test_blid_reset_diagnostics"
    return sensor



class TestRoombaFirmwareVersionSensor:
    """FW-SENSOR (v2.8.3) — RoombaFirmwareVersionSensor reads softwareVer."""

    def _make_sensor(self, software_ver=None):
        from custom_components.roomba_plus.sensor import RoombaFirmwareVersionSensor
        reported = {}
        if software_ver is not None:
            reported["softwareVer"] = software_ver
        s = built(RoombaFirmwareVersionSensor)
        # Set vacuum_state directly — the cached dict set by IRobotEntity.__init__
        s.vacuum_state = reported
        # vacuum attribute needed for new_state_filter (via roomba_reported_state)
        roomba = classic_client()
        roomba.master_state = {"state": {"reported": reported}}
        s.vacuum = roomba
        return s

    def test_returns_version_string(self):
        s = self._make_sensor("3.20.11")
        assert s.native_value == "3.20.11"

    def test_returns_none_when_absent(self):
        s = self._make_sensor(None)
        assert s.native_value is None

    def test_state_filter_gates_on_softwarever(self):
        s = self._make_sensor()
        assert s.new_state_filter({"softwareVer": "3.20.11"}) is True
        assert s.new_state_filter({"signal": {}}) is False

    def test_translation_key(self):
        from custom_components.roomba_plus.sensor import RoombaFirmwareVersionSensor
        assert RoombaFirmwareVersionSensor.entity_description.translation_key == "firmware_version"


class TestResetDiagnosticsSensor:
    """RESET-DIAGNOSTICS (v3.2.0) — bbrstinfo reset-cause breakdown."""

    def test_native_value_is_safety_reset_count(self):
        sensor = _make_reset_diagnostics_sensor({
            "bbrstinfo": {"nNavRst": 87, "nMobRst": 78, "nSafRst": 4, "safCauses": [18, 18, 21, 21]}
        })
        assert sensor.native_value == 4

    def test_none_when_bbrstinfo_absent(self):
        sensor = _make_reset_diagnostics_sensor({})
        assert sensor.native_value is None
        assert sensor.extra_state_attributes == {
            "nav_resets": None, "mobility_resets": None,
            "safety_resets": None, "safety_reset_causes": None,
        }

    def test_attributes_full_breakdown(self):
        sensor = _make_reset_diagnostics_sensor({
            "bbrstinfo": {"nNavRst": 87, "nMobRst": 78, "nSafRst": 4, "safCauses": [18, 18, 21, 21]}
        })
        attrs = sensor.extra_state_attributes
        assert attrs["nav_resets"] == 87
        assert attrs["mobility_resets"] == 78
        assert attrs["safety_resets"] == 4
        assert attrs["safety_reset_causes"] == [18, 18, 21, 21]
        assert "oom_resets" not in attrs

    def test_oom_resets_included_only_when_present(self):
        """nOomRst confirmed j-series-only (absent on Braava) — must not
        appear as None/0 on robots whose firmware never reports it."""
        sensor = _make_reset_diagnostics_sensor({
            "bbrstinfo": {"nNavRst": 197, "nOomRst": 2, "nMobRst": 199, "nSafRst": 0, "safCauses": []}
        })
        attrs = sensor.extra_state_attributes
        assert attrs["oom_resets"] == 2

    def test_no_oom_resets_key_on_braava(self):
        sensor = _make_reset_diagnostics_sensor({
            "bbrstinfo": {"nNavRst": 87, "nMapLoadRst": 0, "nMobRst": 78, "nSafRst": 4, "safCauses": []}
        })
        assert "oom_resets" not in sensor.extra_state_attributes

    def test_translation_key_is_summary_noun_phrase(self):
        """The prior key ("reset_diagnostics") resolved to an imperative-
        looking display name for a passive counter sensor.
        """
        roomba = classic_client()
        roomba.master_state = {"state": {"reported": {}}}
        sensor = RoombaResetDiagnosticsSensor(roomba, "test_blid")
        assert sensor.translation_key == "reset_diagnostics_summary"

    def test_unique_id_and_entity_id_construction_unchanged(self):
        """The translation_key rename affects display name only; unique_id
        (and thus the initial entity_id) must stay byte-for-byte identical
        so existing entity registrations are not broken.
        """
        roomba = classic_client()
        roomba.master_state = {"state": {"reported": {}}}
        sensor = RoombaResetDiagnosticsSensor(roomba, "test_blid")
        assert sensor.unique_id == "roomba_plus_test_blid_reset_diagnostics"
        assert sensor.suggested_object_id == "reset_diagnostics"


# ── Bad cloud values, missing fields, foreign entities ──

class TestRawStateSensor:

    def _sensor(self, state):
        from custom_components.roomba_plus.sensor_diagnostics import RawStateSensor

        s = built(RawStateSensor)
        s.vacuum_state = state
        return s

    def test_value_is_the_number_of_reported_keys(self):
        assert self._sensor({"a": 1, "b": 2}).native_value == 2

    def test_nested_values_become_json_strings(self):
        attrs = self._sensor({"batPct": 90, "cap": {"maps": 3}, "l": [1, 2]}).extra_state_attributes
        assert attrs["batPct"] == 90
        assert attrs["cap"] == '{"maps": 3}'
        assert attrs["l"] == "[1, 2]"

    def test_it_updates_on_every_message(self):
        assert self._sensor({}).new_state_filter({"signal": {}}) is True


class TestOptimalCleanWindow:

    def test_a_window_already_past_today_is_tomorrow(self):
        import datetime as dt

        from homeassistant.util import dt as dt_util

        from custom_components.roomba_plus.sensor_diagnostics import RoombaOptimalCleanWindow

        s = built(RoombaOptimalCleanWindow)
        now = dt_util.now()
        s._config_entry = make_entry()
        s._config_entry.runtime_data.presence_manager = MagicMock()
        s._config_entry.runtime_data.presence_manager.preferred_window.return_value = (0, now.hour)
        value = s.native_value
        assert value > now
        assert value.hour == now.hour and value.date() > now.date() or value.date() == (now + dt.timedelta(days=1)).date()


    def test_the_hour_is_home_assistants(self, freezer):
        """The hour was learned in its zone and shown in that of the process,
        which is UTC in many containers."""
        import datetime as dt

        from homeassistant.util import dt as dt_util

        from custom_components.roomba_plus.sensor_diagnostics import RoombaOptimalCleanWindow

        freezer.move_to("2026-06-01T00:00:00+00:00")
        s = built(RoombaOptimalCleanWindow)
        s._config_entry = make_entry()
        s._config_entry.runtime_data.presence_manager = MagicMock()
        s._config_entry.runtime_data.presence_manager.preferred_window.return_value = (0, 15)
        before = dt_util.get_default_time_zone()
        dt_util.set_default_time_zone(dt_util.get_time_zone("Asia/Tokyo"))
        try:
            assert s.native_value == dt.datetime(2026, 6, 1, 6, tzinfo=dt.timezone.utc)
        finally:
            dt_util.set_default_time_zone(before)


class TestIntegrationHealthSensor:

    @pytest.mark.asyncio
    async def test_the_periodic_tick_is_started_and_stopped(self, monkeypatch):
        from custom_components.roomba_plus import sensor_diagnostics as sd
        from custom_components.roomba_plus.entity import IRobotEntity

        s = built(sd.RoombaIntegrationHealthSensor)
        s.hass = hass_mock()
        s._unsub_tick = None
        stop = MagicMock()
        monkeypatch.setattr(sd, "async_track_time_interval", lambda *a, **k: stop)
        monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
        await s.async_added_to_hass()
        assert s._unsub_tick is stop
        await s.async_will_remove_from_hass()
        stop.assert_called_once()
        assert s._unsub_tick is None

    def test_the_value_is_the_computed_score(self, monkeypatch):
        from custom_components.roomba_plus import sensor_diagnostics as sd

        s = built(sd.RoombaIntegrationHealthSensor)
        s.hass, s._entry = make_entry(), MagicMock()
        monkeypatch.setattr(sd, "_compute_integration_health", lambda _h, _e: (87, {}))
        assert s.native_value == 87


def test_the_reset_causes_sensor_starts_disabled():
    """4.8-3: rarely read, so off on new setups."""
    roomba = classic_client()
    roomba.master_state = {"state": {"reported": {}}}
    assert RoombaResetDiagnosticsSensor(roomba, "test_blid").entity_registry_enabled_default is False
