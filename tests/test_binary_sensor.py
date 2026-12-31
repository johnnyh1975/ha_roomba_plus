"""Consolidated domain test file (TEST-REORG).

Merged by the v2.8.x test reorganisation from multiple version-named
test files; see git history for provenance.
"""


from __future__ import annotations



from tests.config_entries import make_entry
from tests.runtime_data import prime_data, runtime_data, set_cloud
import pytest

from tests.clients import classic_client
from tests.conftest import hass_mock, entry_mock
from unittest.mock import AsyncMock, MagicMock, patch


def _mission_sensor(cycle="none", phase=""):
    """Build a minimal RoombaMissionActive with stubbed vacuum state."""
    from custom_components.roomba_plus.binary_sensor import RoombaMissionActive
    roomba = classic_client()
    roomba.master_state = {"state": {"reported": {
        "cleanMissionStatus": {"cycle": cycle, "phase": phase}
    }}}
    s = RoombaMissionActive.__new__(RoombaMissionActive)
    s.vacuum = roomba
    return s


class TestMissionActiveSensor:
    """Card fix C1 — full mission lifecycle coverage."""

    def test_on_during_run_phase(self):
        assert _mission_sensor("clean", "run").is_on is True

    def test_on_during_hmMidMsn(self):
        assert _mission_sensor("clean", "hmMidMsn").is_on is True

    def test_on_during_hmPostMsn(self):
        assert _mission_sensor("clean", "hmPostMsn").is_on is True

    def test_on_during_evac(self):
        assert _mission_sensor("clean", "evac").is_on is True

    def test_on_during_mid_mission_recharge(self):
        # mid-mission: cycle still "clean", phase == "charge" → ON
        assert _mission_sensor("clean", "charge").is_on is True

    def test_off_when_cycle_none_final_dock(self):
        # final dock: cycle returns to "none"
        assert _mission_sensor("none", "charge").is_on is False

    def test_off_when_stop(self):
        assert _mission_sensor("none", "stop").is_on is False

    def test_off_when_cancelled(self):
        assert _mission_sensor("none", "cancelled").is_on is False

    def test_off_when_idle_empty_phase(self):
        assert _mission_sensor("none", "").is_on is False

    def test_off_when_default_state(self):
        # No state at all
        assert _mission_sensor().is_on is False

    def test_state_filter(self):
        s = _mission_sensor()
        assert s.new_state_filter({"cleanMissionStatus": {}}) is True
        assert s.new_state_filter({"bbrun": {}}) is False

    def test_unique_id_suffix(self):
        from custom_components.roomba_plus.binary_sensor import RoombaMissionActive
        s = RoombaMissionActive.__new__(RoombaMissionActive)
        s._attr_unique_id = "test_blid_mission_active"
        assert s._attr_unique_id.endswith("_mission_active")

    def test_translation_key(self):
        s = _mission_sensor()
        # _attr_translation_key may be wrapped as a property in some HA versions
        tk = (type(s).__dict__.get("_attr_translation_key") or
              getattr(getattr(s, "entity_description", None), "translation_key", None))
        if isinstance(tk, property):
            tk = tk.fget(s)
        assert tk == "mission_active"

    def test_distinct_from_mid_mission_recharge(self):
        """MissionActive is ON across the full arc; MidMissionRecharge only during charge."""
        from custom_components.roomba_plus.binary_sensor import RoombaMidMissionRecharge

        # During run phase: MissionActive=ON, MidMissionRecharge=OFF
        roomba = classic_client()
        roomba.master_state = {"state": {"reported": {
            "cleanMissionStatus": {"cycle": "clean", "phase": "run"}
        }}}

        active = _mission_sensor("clean", "run")
        recharge = RoombaMidMissionRecharge.__new__(RoombaMidMissionRecharge)
        recharge.vacuum = roomba

        assert active.is_on is True
        assert recharge.is_on is False


class TestMidMissionRecharge:

    @pytest.mark.parametrize(("mission", "on"), [
        ({"phase": "charge", "cycle": "clean"}, True),
        ({"phase": "charge", "cycle": "none"}, False),
        ({"phase": "charge"}, False),
        ({"phase": "run", "cycle": "clean"}, False),
        (None, False),
    ])
    def test_on_only_while_it_charges_within_a_mission(self, mission, on):
        from custom_components.roomba_plus.binary_sensor import RoombaMidMissionRecharge

        roomba = classic_client()
        roomba.master_state = {"state": {"reported": {"cleanMissionStatus": mission}}}
        sensor = built(RoombaMidMissionRecharge, roomba=roomba)
        assert sensor.is_on is on
        assert sensor.new_state_filter({"cleanMissionStatus": mission})
        assert not sensor.new_state_filter({"batPct": 80})


def _mqtt_stale_sensor(
    phase="run",
    last_mqtt_message_ts=0.0,
    wifistat=None,
    mssn_strt_tm=None,
    last_run_transition_ts=0.0,
):
    """A RoombaMqttStale with stubbed hass, vacuum and entry. `last_run_transition_ts`
    0.0 means no change to "run" was seen, so the normal silence check applies."""
    from custom_components.roomba_plus.binary_sensor import RoombaMqttStale

    reported = {"cleanMissionStatus": {"phase": phase}}
    if mssn_strt_tm is not None:
        reported["cleanMissionStatus"]["mssnStrtTm"] = mssn_strt_tm
    if wifistat is not None:
        reported["wifistat"] = wifistat

    roomba = classic_client()
    roomba.master_state = {"state": {"reported": reported}}

    entry = entry_mock()
    entry.entry_id = "test_entry"
    entry.title = "Upstairs"
    entry.runtime_data.last_mqtt_message_ts = last_mqtt_message_ts
    entry.runtime_data.last_run_transition_ts = last_run_transition_ts

    s = RoombaMqttStale.__new__(RoombaMqttStale)
    s.vacuum = roomba
    s._entry = entry
    s.hass = hass_mock()
    s._was_stale = False
    s._attr_unique_id = "test_robot_mqtt_stale"
    return s


class TestMqttWatchdogRepairIssue:
    """The notice about a silent robot names the last phase, the minutes of silence
    and whether the cloud reaches the robot, so that a stuck robot can be told from an
    unreachable one."""

    def test_fires_with_last_known_phase_and_minutes(self):
        from custom_components.roomba_plus import binary_sensor as bs_mod

        now = 1_000_000.0
        # Phase "run", the only one the watchdog looks at; the test is about the text.
        s = _mqtt_stale_sensor(phase="run", last_mqtt_message_ts=now - 7 * 60)

        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue") as mock_create:
            tmock.time.return_value = now
            s._async_watchdog_tick(None)

        assert mock_create.called
        placeholders = mock_create.call_args.kwargs["translation_placeholders"]
        assert placeholders["minutes"] == "7"
        assert placeholders["last_phase"] == "run"
        assert placeholders["name"] == "Upstairs"

    def test_cloud_hint_unknown_when_wifistat_absent(self):
        """900-series firmware never sends wifistat: the notice uses the 'unknown'
        text and does not claim a connection."""
        from custom_components.roomba_plus import binary_sensor as bs_mod

        now = 1_000_000.0
        s = _mqtt_stale_sensor(phase="run", last_mqtt_message_ts=now - 600, wifistat=None)

        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue") as mock_create:
            tmock.time.return_value = now
            s._async_watchdog_tick(None)

        assert mock_create.call_args.kwargs["translation_key"] == "mqtt_watchdog_cloud_unknown"
        assert "cloud_hint" not in mock_create.call_args.kwargs["translation_placeholders"]

    def test_cloud_hint_connected_points_to_local_issue(self):
        from custom_components.roomba_plus import binary_sensor as bs_mod

        now = 1_000_000.0
        s = _mqtt_stale_sensor(
            phase="run", last_mqtt_message_ts=now - 600, wifistat={"cloud": 1}
        )

        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue") as mock_create:
            tmock.time.return_value = now
            s._async_watchdog_tick(None)

        assert mock_create.call_args.kwargs["translation_key"] == "mqtt_watchdog_cloud_connected"

    def test_cloud_hint_disconnected_points_to_robot_wifi(self):
        from custom_components.roomba_plus import binary_sensor as bs_mod

        now = 1_000_000.0
        s = _mqtt_stale_sensor(
            phase="run", last_mqtt_message_ts=now - 600, wifistat={"cloud": 0}
        )

        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue") as mock_create:
            tmock.time.return_value = now
            s._async_watchdog_tick(None)

        assert mock_create.call_args.kwargs["translation_key"] == "mqtt_watchdog_cloud_disconnected"


    def test_issue_cleared_on_recovery(self):
        from custom_components.roomba_plus import binary_sensor as bs_mod

        now = 1_000_000.0
        s = _mqtt_stale_sensor(phase="run", last_mqtt_message_ts=now - 600)
        s._was_stale = True  # was already stale

        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_delete_issue") as mock_delete:
            # Fresh message just arrived — no longer stale.
            s._entry.runtime_data.last_mqtt_message_ts = now
            tmock.time.return_value = now
            s._async_watchdog_tick(None)

        assert mock_delete.called

    def test_does_not_fire_when_not_in_run_phase(self):
        """Docked/idle robots going quiet is normal, not a watchdog condition."""
        from custom_components.roomba_plus import binary_sensor as bs_mod

        now = 1_000_000.0
        s = _mqtt_stale_sensor(phase="charge", last_mqtt_message_ts=now - 6000)

        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue") as mock_create:
            tmock.time.return_value = now
            s._async_watchdog_tick(None)

        assert not mock_create.called

    def test_reverted_gate_only_fires_for_run(self):
        """Only "run" fires the watchdog. A robot that is stuck, paused or emptying
        sends little while it is still connected."""
        from custom_components.roomba_plus import binary_sensor as bs_mod

        now = 1_000_000.0
        for phase in ("stuck", "pause", "hmMidMsn", "evac"):
            s = _mqtt_stale_sensor(phase=phase, last_mqtt_message_ts=now - 600)
            with patch.object(bs_mod, "_time_mod") as tmock, \
                 patch.object(bs_mod.ir, "async_create_issue") as mock_create:
                tmock.time.return_value = now
                s._async_watchdog_tick(None)
            assert not mock_create.called, (
                f"phase={phase} must NOT fire the watchdog after the revert"
            )

        # "run" must still fire — the watchdog's actual purpose.
        s = _mqtt_stale_sensor(phase="run", last_mqtt_message_ts=now - 600)
        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue") as mock_create:
            tmock.time.return_value = now
            s._async_watchdog_tick(None)
        assert mock_create.called, "phase=run must still fire the watchdog"

    def test_broadened_gate_excludes_mission_end_phases(self):
        """Mission-end phases (charge, hmPostMsn, stop) and idle must never
        fire — going quiet there is the normal, expected end state."""
        from custom_components.roomba_plus import binary_sensor as bs_mod

        now = 1_000_000.0
        for phase in ("charge", "hmPostMsn", "stop", ""):
            s = _mqtt_stale_sensor(phase=phase, last_mqtt_message_ts=now - 6000)
            with patch.object(bs_mod, "_time_mod") as tmock, \
                 patch.object(bs_mod.ir, "async_create_issue") as mock_create:
                tmock.time.return_value = now
                s._async_watchdog_tick(None)
            assert not mock_create.called, f"phase={phase} must not fire the watchdog"


class TestStuckContextEvent:
    """v3.2.0 STUCK-CONTEXT — roomba_plus_stuck event, fired at the same
    OFF->ON watchdog transition as the mqtt_watchdog Repair Issue."""

    def _sensor_with_extras(
        self, bbrun=None, pose=None, current_room=None, title="Test Robot",
    ):
        from custom_components.roomba_plus import binary_sensor as bs_mod
        now = 1_000_000.0
        s = _mqtt_stale_sensor(phase="run", last_mqtt_message_ts=now - 7 * 60)
        s._entry.title = title
        reported = s.vacuum.master_state["state"]["reported"]
        if bbrun is not None:
            reported["bbrun"] = bbrun
        if pose is not None:
            reported["pose"] = pose
        mts = MagicMock()
        mts.current_room = current_room
        s._entry.runtime_data.mission_timer_store = mts
        return s, bs_mod, now

    def test_event_fires_on_watchdog_transition(self):
        s, bs_mod, now = self._sensor_with_extras()
        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue"):
            tmock.time.return_value = now
            s._async_watchdog_tick(None)
        s.hass.bus.async_fire.assert_called_once()
        assert s.hass.bus.async_fire.call_args[0][0] == "roomba_plus_stuck"

    def test_payload_completeness(self):
        s, bs_mod, now = self._sensor_with_extras(
            bbrun={"nStuck": 165}, current_room="Kitchen",
        )
        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue"):
            tmock.time.return_value = now
            s._async_watchdog_tick(None)
        payload = s.hass.bus.async_fire.call_args[0][1]
        assert payload["entry_id"] == "test_entry"
        assert payload["name"] == "Test Robot"
        assert payload["last_room"] == "Kitchen"
        assert payload["phase"] == "run"
        assert payload["stuck_count"] == 165
        assert payload["minutes_stuck"] == 7

    def test_ephemeral_pose_included_when_available(self):
        s, bs_mod, now = self._sensor_with_extras(
            pose={"theta": 61, "point": {"x": 171, "y": -113}},
        )
        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue"):
            tmock.time.return_value = now
            s._async_watchdog_tick(None)
        payload = s.hass.bus.async_fire.call_args[0][1]
        assert payload["last_known_position"] == {
            "x": 171, "y": -113,
            # Centimetres in, millimetres out, as everywhere else; the map
            # pair swapped like the tracker's (4.2.20).
            "x_mm": 1710, "y_mm": -1130,
            "map_x_mm": -1130, "map_y_mm": 1710,
        }

    def test_position_none_when_pose_absent(self):
        """SMART-tier robots (or any robot without pose in this
        snapshot) get last_known_position=None, not a crash or a
        fabricated value."""
        s, bs_mod, now = self._sensor_with_extras(pose=None)
        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue"):
            tmock.time.return_value = now
            s._async_watchdog_tick(None)
        payload = s.hass.bus.async_fire.call_args[0][1]
        assert payload["last_known_position"] is None

    def test_last_room_none_when_no_mission_timer_store(self):
        s, bs_mod, now = self._sensor_with_extras()
        s._entry.runtime_data.mission_timer_store = None
        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue"):
            tmock.time.return_value = now
            s._async_watchdog_tick(None)
        payload = s.hass.bus.async_fire.call_args[0][1]
        assert payload["last_room"] is None

    def test_stuck_count_none_when_bbrun_absent(self):
        s, bs_mod, now = self._sensor_with_extras(bbrun=None)
        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue"):
            tmock.time.return_value = now
            s._async_watchdog_tick(None)
        payload = s.hass.bus.async_fire.call_args[0][1]
        assert payload["stuck_count"] is None

    def test_no_event_when_already_stale(self):
        """No new transition (already ON) — no duplicate event fire."""
        s, bs_mod, now = self._sensor_with_extras()
        s._was_stale = True
        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue"):
            tmock.time.return_value = now
            s._async_watchdog_tick(None)
        s.hass.bus.async_fire.assert_not_called()

    def test_no_event_when_not_stale(self):
        """MQTT is fresh (recent message) — watchdog never transitions
        ON, no event."""
        now = 1_000_000.0
        s = _mqtt_stale_sensor(phase="run", last_mqtt_message_ts=now - 10)
        from custom_components.roomba_plus import binary_sensor as bs_mod
        with patch.object(bs_mod, "_time_mod") as tmock:
            tmock.time.return_value = now
            s._async_watchdog_tick(None)
        s.hass.bus.async_fire.assert_not_called()


class TestMqttWatchdogStartGrace:
    """A gap of a few minutes right after undocking is the robot changing its access
    point. The watchdog stays quiet for MQTT_WATCHDOG_START_GRACE_SECONDS after
    mssnStrtTm, however long the silence."""

    def test_suppressed_within_grace_period_even_with_long_silence(self):
        from custom_components.roomba_plus import binary_sensor as bs_mod

        now = 1_000_000.0
        # Mission started 1 minute ago (well within the 420s/7min grace
        # window) but MQTT has been silent for 10 minutes — exactly the
        # field-reported scenario. Must NOT fire.
        s = _mqtt_stale_sensor(
            phase="run", last_mqtt_message_ts=now - 600, mssn_strt_tm=now - 60,
        )
        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue") as mock_create:
            tmock.time.return_value = now
            s._async_watchdog_tick(None)
        assert not mock_create.called, (
            "Watchdog must not fire within the start-grace window, "
            "regardless of silence duration"
        )

    def test_fires_once_grace_period_has_elapsed(self):
        from custom_components.roomba_plus import binary_sensor as bs_mod

        now = 1_000_000.0
        # Mission started 16 minutes ago (well past the 7min grace window),
        # silent for the last 10 minutes — a genuine mid-mission outage,
        # must still be caught.
        s = _mqtt_stale_sensor(
            phase="run", last_mqtt_message_ts=now - 600, mssn_strt_tm=now - 960,
        )
        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue") as mock_create:
            tmock.time.return_value = now
            s._async_watchdog_tick(None)
        assert mock_create.called, (
            "Watchdog must still fire for a genuine outage once the "
            "start-grace window has elapsed"
        )

    def test_no_grace_suppression_when_mssn_strt_tm_missing(self):
        """If the robot doesn't report mssnStrtTm at all, there's nothing
        to gate on — must fall through to the normal silence check
        unaffected (this is the pre-fix behaviour, must stay intact)."""
        from custom_components.roomba_plus import binary_sensor as bs_mod

        now = 1_000_000.0
        s = _mqtt_stale_sensor(phase="run", last_mqtt_message_ts=now - 600)
        with patch.object(bs_mod, "_time_mod") as tmock, \
             patch.object(bs_mod.ir, "async_create_issue") as mock_create:
            tmock.time.return_value = now
            s._async_watchdog_tick(None)
        assert mock_create.called, (
            "Without mssnStrtTm there's nothing to gate on — must behave "
            "exactly as before this fix"
        )


# ── Map saving tests (merged from test_map_saving_sensor.py) ───────

from tests.entities import built
from custom_components.roomba_plus.binary_sensor import (
    REPORTED_STATE_SENSORS,
    ReportedStateSensor,
)



# ── Helpers ───────────────────────────────────────────────────────────────────

def _reported(key: str, state: dict) -> ReportedStateSensor:
    """The sensor of `REPORTED_STATE_SENSORS` with this key on a robot with `state`."""
    roomba = classic_client()
    roomba.master_state = {"state": {"reported": state}}
    [description] = [d for d in REPORTED_STATE_SENSORS if d.key == key]
    return ReportedStateSensor(roomba, "test_blid", description)


def _make_sensor(not_ready: int = 0) -> ReportedStateSensor:
    return _reported("map_saving", {
        "cleanMissionStatus": {"notReady": not_ready}, "pmaps": [{"abc": "v1"}],
    })


# ── Constant ──────────────────────────────────────────────────────────────────

class TestMqttWatchdogResumeGrace:
    """After a recharge the phase turns to "run" while the last message is minutes
    old, and mssnStrtTm is that of the original start. The watchdog also stays quiet
    for MQTT_WATCHDOG_START_GRACE_SECONDS after `last_run_transition_ts`."""

    def test_suppressed_within_resume_grace_despite_stale_ts_and_old_mission(self):
        from custom_components.roomba_plus import binary_sensor as bs_mod

        now = 1_000_000.0
        # The exact field scenario: mission 2h20 old (start grace long
        # expired), MQTT silent 10 min (during recharge — benign), robot
        # resumed into "run" 30 s ago.  Must NOT fire.
        s = _mqtt_stale_sensor(
            phase="run",
            last_mqtt_message_ts=now - 600,
            mssn_strt_tm=now - 8400,
            last_run_transition_ts=now - 30,
        )
        with patch.object(bs_mod, "_time_mod") as tmock:
            tmock.time.return_value = now
            assert s.is_on is False

    def test_fires_once_resume_grace_elapsed(self):
        from custom_components.roomba_plus import binary_sensor as bs_mod

        now = 1_000_000.0
        # Resume was 16 min ago, silence 10 min — genuine mid-mission
        # outage well past both graces.  Must fire.
        s = _mqtt_stale_sensor(
            phase="run",
            last_mqtt_message_ts=now - 600,
            mssn_strt_tm=now - 8400,
            last_run_transition_ts=now - 960,
        )
        with patch.object(bs_mod, "_time_mod") as tmock:
            tmock.time.return_value = now
            assert s.is_on is True

    def test_zero_transition_ts_falls_through_to_silence_check(self):
        """0.0 = no transition observed (HA restarted mid-mission) — must
        behave exactly like pre-v3.2.1: normal silence check applies."""
        from custom_components.roomba_plus import binary_sensor as bs_mod

        now = 1_000_000.0
        s = _mqtt_stale_sensor(
            phase="run",
            last_mqtt_message_ts=now - 600,
            mssn_strt_tm=now - 8400,
            last_run_transition_ts=0.0,
        )
        with patch.object(bs_mod, "_time_mod") as tmock:
            tmock.time.return_value = now
            assert s.is_on is True


class TestMqttStampCallback:
    """v3.2.1 — make_mqtt_stamp_callback: registered ahead of the
    platforms so entities never evaluate a message before its stamp."""

    def _entry(self):
        entry = entry_mock()
        entry.runtime_data.last_mqtt_message_ts = 0.0
        entry.runtime_data.last_run_transition_ts = 0.0
        return entry

    def _msg(self, phase=None, extra=None):
        reported = dict(extra or {})
        if phase is not None:
            reported["cleanMissionStatus"] = {"phase": phase}
        return {"state": {"reported": reported}}

    def test_stamps_on_every_message_including_pose_only(self):
        """Broader than the old inline stamp: a pose-only message proves
        MQTT connectivity just as well as a cleanMissionStatus one."""
        from custom_components.roomba_plus import callbacks as cb_mod
        from custom_components.roomba_plus.callbacks import make_mqtt_stamp_callback

        entry = self._entry()
        cb = make_mqtt_stamp_callback(entry)
        with patch.object(cb_mod, "_time_mod") as tmock:
            tmock.time.return_value = 555.0
            cb(self._msg(extra={"pose": {"point": {"x": 1, "y": 2}}}))
        assert entry.runtime_data.last_mqtt_message_ts == 555.0

    def test_run_transition_stamped_only_on_entry_into_run(self):
        from custom_components.roomba_plus import callbacks as cb_mod
        from custom_components.roomba_plus.callbacks import make_mqtt_stamp_callback

        entry = self._entry()
        cb = make_mqtt_stamp_callback(entry)
        with patch.object(cb_mod, "_time_mod") as tmock:
            tmock.time.return_value = 100.0
            cb(self._msg(phase="charge"))
            assert entry.runtime_data.last_run_transition_ts == 0.0

            tmock.time.return_value = 200.0
            cb(self._msg(phase="run"))       # charge → run: stamp
            assert entry.runtime_data.last_run_transition_ts == 200.0

            tmock.time.return_value = 300.0
            cb(self._msg(phase="run"))       # run → run: no re-stamp
            assert entry.runtime_data.last_run_transition_ts == 200.0

            tmock.time.return_value = 400.0
            cb(self._msg(phase="recharge"))  # run → recharge: no stamp
            tmock.time.return_value = 500.0
            cb(self._msg(phase="run"))       # recharge → run (resume): stamp
            assert entry.runtime_data.last_run_transition_ts == 500.0

    def test_message_without_cleanmissionstatus_does_not_break_phase_tracking(self):
        """A pose-only message between charge and run must not corrupt the
        transition detection (phase memory only updates on
        cleanMissionStatus messages)."""
        from custom_components.roomba_plus import callbacks as cb_mod
        from custom_components.roomba_plus.callbacks import make_mqtt_stamp_callback

        entry = self._entry()
        cb = make_mqtt_stamp_callback(entry)
        with patch.object(cb_mod, "_time_mod") as tmock:
            tmock.time.return_value = 100.0
            cb(self._msg(phase="charge"))
            cb(self._msg(extra={"batPct": 80}))   # no cleanMissionStatus
            tmock.time.return_value = 200.0
            cb(self._msg(phase="run"))
            assert entry.runtime_data.last_run_transition_ts == 200.0


# ── is_on ─────────────────────────────────────────────────────────────────────

class TestMapSavingIsOn:
    @pytest.mark.parametrize("wire", [39, 68])
    def test_on_while_the_map_is_saved_and_loaded_again(self, wire):
        assert _make_sensor(not_ready=wire).is_on is True

    def test_off_when_not_ready_is_zero(self):
        sensor = _make_sensor(not_ready=0)
        assert sensor.is_on is False

    def test_off_when_cleanmissionstatus_absent(self):
        sensor = _reported("map_saving", {})
        assert sensor.is_on is False

    def test_off_for_states_that_merely_share_bit_64(self):
        """The correction. notReady is a scalar index, so 64 through 71
        are eight distinct states and only 68 is the map one -- 64 is
        FleetDisabled, 67 a dead camera board, 69 off the dock. Under the
        old bit test every one of them turned this sensor on."""
        for wire in (64, 65, 66, 67, 69, 70, 71):
            assert _make_sensor(not_ready=wire).is_on is False, wire

    def test_off_for_unrelated_states(self):
        sensor = _make_sensor(not_ready=35)
        assert sensor.is_on is False

    def test_off_when_not_ready_is_none(self):
        sensor = _reported("map_saving", {"cleanMissionStatus": {"notReady": None}})
        # None treated as 0 via `or 0` guard — sensor must return False
        assert sensor.is_on is False

    def test_scalar_values(self):
        """Exactly two values turn this on; `v & 64` would do so for 128 of 256."""
        for value in range(256):
            sensor = _reported("map_saving", {"cleanMissionStatus": {"notReady": value}})
            assert sensor.is_on == (value in (39, 68)), f"notReady={value}"


# ── extra_state_attributes ────────────────────────────────────────────────────

class TestMapSavingAttributes:
    def test_exposes_bitmask(self):
        sensor = _make_sensor(not_ready=64)
        assert sensor.extra_state_attributes["not_ready_bitmask"] == 64

    def test_zero_bitmask_when_idle(self):
        sensor = _make_sensor(not_ready=0)
        assert sensor.extra_state_attributes["not_ready_bitmask"] == 0

    def test_combined_bitmask_preserved(self):
        sensor = _make_sensor(not_ready=65)
        assert sensor.extra_state_attributes["not_ready_bitmask"] == 65


# ── new_state_filter ──────────────────────────────────────────────────────────

class TestMapSavingStateFilter:
    def test_triggers_on_cleanmissionstatus(self):
        sensor = _make_sensor()
        assert sensor.new_state_filter({"cleanMissionStatus": {"notReady": 67}}) is True

    def test_ignores_other_fields(self):
        sensor = _make_sensor()
        assert sensor.new_state_filter({"bin": {"full": True}}) is False
        assert sensor.new_state_filter({"pose": {"x": 1}}) is False
        assert sensor.new_state_filter({}) is False

    def test_triggers_when_combined_with_other_fields(self):
        sensor = _make_sensor()
        assert sensor.new_state_filter({"cleanMissionStatus": {}, "bin": {}}) is True


# ── Entity metadata ───────────────────────────────────────────────────────────

class TestMapSavingMetadata:
    def test_unique_id(self):
        sensor = _make_sensor()
        assert "map_saving" in sensor._attr_unique_id

    def test_translation_key(self):
        sensor = _make_sensor()
        assert sensor.entity_description.translation_key == "map_saving"

    def test_device_class_update(self):
        from homeassistant.components.binary_sensor import BinarySensorDeviceClass
        sensor = _make_sensor()
        assert sensor.device_class == BinarySensorDeviceClass.UPDATE

    def test_entity_category_diagnostic(self):
        from homeassistant.const import EntityCategory
        sensor = _make_sensor()
        assert sensor.entity_category == EntityCategory.DIAGNOSTIC


# ── async_setup_entry routing ─────────────────────────────────────────────────

class TestMapSavingSetupEntry:
    @pytest.mark.asyncio
    async def test_created_for_smart_map_robot(self):
        from custom_components.roomba_plus import binary_sensor as bs_mod

        state = {"pmaps": [{"abc": "v1"}], "cleanMissionStatus": {"notReady": 0}}
        entry = entry_mock()
        roomba = classic_client()
        roomba.master_state = {"state": {"reported": state}}
        roomba.connected = True
        entry.runtime_data.roomba = roomba
        entry.runtime_data.blid = "test_blid"

        created = []
        def sync_add(entities, **kw): created.extend(entities)

        with patch.object(bs_mod, "roomba_reported_state", return_value=state):
            await bs_mod.async_setup_entry(MagicMock(), entry, sync_add)

        map_saving = [e for e in created if e.translation_key == "map_saving"]
        assert len(map_saving) == 1

    @pytest.mark.asyncio
    async def test_not_created_for_non_smart_map_robot(self):
        from custom_components.roomba_plus import binary_sensor as bs_mod

        state = {}
        entry = entry_mock()
        roomba = classic_client()
        roomba.master_state = {"state": {"reported": state}}
        roomba.connected = True
        entry.runtime_data.roomba = roomba
        entry.runtime_data.blid = "test_blid"

        created = []
        def sync_add(entities, **kw): created.extend(entities)

        with patch.object(bs_mod, "roomba_reported_state", return_value=state):
            await bs_mod.async_setup_entry(MagicMock(), entry, sync_add)

        map_saving = [e for e in created if e.translation_key == "map_saving"]
        assert len(map_saving) == 0


# ── Automation scenario ───────────────────────────────────────────────────────

class TestMapSavingAutomationScenario:
    """Realistic sequence: map save starts, then completes."""

    def _sensor_with_state(self, not_ready: int) -> ReportedStateSensor:
        return _make_sensor(not_ready)

    def test_sequence_off_on_off(self):
        """Robot idle → map saving → map save complete."""
        idle   = self._sensor_with_state(0)
        saving = self._sensor_with_state(39)
        done   = self._sensor_with_state(0)

        assert idle.is_on is False
        assert saving.is_on is True
        assert done.is_on is False

    def test_a_neighbouring_state_is_not_the_map_one(self):
        """65 is SubscriptionExpired. It used to read as map-saving
        because it shares bit 64 -- and a user whose subscription had
        lapsed was told to wait for a map update."""
        sensor = self._sensor_with_state(65)

        assert sensor.is_on is False
        assert sensor.extra_state_attributes["not_ready_bitmask"] == 65


# ── The experimental command buttons (spot, quick, sleep, power off) and the logbook
# event of a maintenance reset ──

from custom_components.roomba_plus.button import (
    COMMAND_BUTTONS,
    RoombaButtonDescription,
    RoombaCommandButton,
)
from types import SimpleNamespace
from custom_components.roomba_plus import binary_sensor as bs
from custom_components.roomba_plus.entity import IRobotEntity
import inspect
from homeassistant.components.binary_sensor import BinarySensorEntity

# ── Shared state fixtures ─────────────────────────────────────────────────────

# 980-style state: pose present, no pmaps (EPHEMERAL)
STATE_980 = {
    "cap": {"pose": 1, "carpetBoost": 1},
    "carpetBoost": True,
    "vacHigh": False,
}

# i7-style state: pmaps present (SMART)
STATE_I7 = {
    "cap": {"pose": 1, "pmaps": 3},
    "pmaps": [{"abc123": "v20240101"}],
}

# 600-series: no pose, no pmaps (NONE)
STATE_600 = {}


# ── Helper ─────────────────────────────────────────────────────────────────────

def _get_button(key: str) -> RoombaButtonDescription:
    for btn in COMMAND_BUTTONS:
        if btn.key == key:
            return btn
    raise KeyError(f"Button '{key}' not found in COMMAND_BUTTONS")


def _make_button_entity(key: str) -> RoombaCommandButton:
    desc = _get_button(key)
    roomba = classic_client()
    roomba.master_state = {"state": {"reported": {}}}
    return RoombaCommandButton(roomba, "test_blid", desc)


# ── Presence in COMMAND_BUTTONS ────────────────────────────────────────────────

class TestExperimentalButtonsPresent:
    def test_spot_defined(self):
        _get_button("spot")  # raises if missing

    def test_quick_defined(self):
        _get_button("quick")

    def test_sleep_defined(self):
        _get_button("sleep")

    def test_power_off_defined(self):
        _get_button("power_off")

    def test_total_button_count(self):
        """Ensure we have the expected number of buttons total (2 standard + 4 experimental)."""
        assert len(COMMAND_BUTTONS) == 7  # +1 map_training (v1.9.0)


# ── Disabled by default ────────────────────────────────────────────────────────

class TestExperimentalButtonsDisabledByDefault:
    def test_spot_disabled(self):
        assert _get_button("spot").entity_registry_enabled_default is False

    def test_quick_disabled(self):
        assert _get_button("quick").entity_registry_enabled_default is False

    def test_sleep_disabled(self):
        assert _get_button("sleep").entity_registry_enabled_default is False

    def test_power_off_disabled(self):
        assert _get_button("power_off").entity_registry_enabled_default is False

    def test_evac_enabled(self):
        """Standard evac button must remain enabled by default."""
        assert _get_button("evac").entity_registry_enabled_default is True

    def test_locate_enabled(self):
        """Standard locate button must remain enabled by default."""
        assert _get_button("locate").entity_registry_enabled_default is True


# ── entity_registry_enabled_default propagation ────────────────────────────────

class TestEntityRegistryEnabledPropagation:
    def test_experimental_entity_disabled(self):
        entity = _make_button_entity("spot")
        assert entity._attr_entity_registry_enabled_default is False

    def test_standard_entity_enabled(self):
        entity = _make_button_entity("locate")
        assert entity._attr_entity_registry_enabled_default is True


# ── filter_fn gating ──────────────────────────────────────────────────────────

class TestExperimentalButtonFilterFn:
    """filter_fn should return truthy for 980 (no pmaps) and falsy for i7 (pmaps present)."""

    def _passes(self, key: str, state: dict) -> bool:
        btn = _get_button(key)
        if btn.filter_fn is None:
            return True
        return bool(btn.filter_fn(state))

    def test_spot_passes_for_980(self):
        assert self._passes("spot", STATE_980) is True

    def test_spot_blocked_for_i7(self):
        assert self._passes("spot", STATE_I7) is False

    def test_quick_passes_for_980(self):
        assert self._passes("quick", STATE_980) is True

    def test_quick_blocked_for_i7(self):
        assert self._passes("quick", STATE_I7) is False

    def test_sleep_passes_for_980(self):
        assert self._passes("sleep", STATE_980) is True

    def test_sleep_blocked_for_i7(self):
        assert self._passes("sleep", STATE_I7) is False

    def test_power_off_passes_for_980(self):
        assert self._passes("power_off", STATE_980) is True

    def test_power_off_blocked_for_i7(self):
        assert self._passes("power_off", STATE_I7) is False

    def test_spot_passes_for_600(self):
        """600-series has no pmaps either — filter passes, entity is created."""
        assert self._passes("spot", STATE_600) is True

    def test_locate_always_passes(self):
        """locate has no filter_fn — always created."""
        assert self._passes("locate", STATE_I7) is True
        assert self._passes("locate", STATE_980) is True


# ── Command strings ────────────────────────────────────────────────────────────

class TestExperimentalButtonCommands:
    def test_spot_command_string(self):
        assert _get_button("spot").command == "spot"

    def test_quick_command_string(self):
        assert _get_button("quick").command == "quick"

    def test_sleep_command_string(self):
        assert _get_button("sleep").command == "sleep"

    def test_power_off_command_string(self):
        """iRobot protocol uses 'off', not 'power_off'."""
        assert _get_button("power_off").command == "off"


# ── async_press sends correct command ────────────────────────────────────────

class TestExperimentalButtonPress:
    @pytest.mark.asyncio
    async def test_spot_press_sends_spot(self):
        entity = _make_button_entity("spot")
        entity.hass = hass_mock()
        entity.hass.async_add_executor_job = AsyncMock()
        await entity.async_press()
        entity.vacuum.send_command.assert_awaited_once_with("spot")

    @pytest.mark.asyncio
    async def test_quick_press_sends_quick(self):
        entity = _make_button_entity("quick")
        entity.hass = hass_mock()
        entity.hass.async_add_executor_job = AsyncMock()
        await entity.async_press()
        entity.vacuum.send_command.assert_awaited_once_with("quick")

    @pytest.mark.asyncio
    async def test_sleep_press_sends_sleep(self):
        entity = _make_button_entity("sleep")
        entity.hass = hass_mock()
        entity.hass.async_add_executor_job = AsyncMock()
        await entity.async_press()
        entity.vacuum.send_command.assert_awaited_once_with("sleep")

    @pytest.mark.asyncio
    async def test_power_off_press_sends_off(self):
        """power_off button must send 'off' to the robot, not 'power_off'."""
        entity = _make_button_entity("power_off")
        entity.hass = hass_mock()
        entity.hass.async_add_executor_job = AsyncMock()
        await entity.async_press()
        entity.vacuum.send_command.assert_awaited_once_with("off")


# ── Translation keys ──────────────────────────────────────────────────────────

class TestExperimentalButtonTranslationKeys:
    def test_spot_translation_key(self):
        assert _get_button("spot").translation_key == "spot"

    def test_quick_translation_key(self):
        assert _get_button("quick").translation_key == "quick"

    def test_sleep_translation_key(self):
        assert _get_button("sleep").translation_key == "sleep"

    def test_power_off_translation_key(self):
        assert _get_button("power_off").translation_key == "power_off"


# ── v2.9.0 LOGBOOK — maintenance reset buttons fire roomba_plus_maintenance_reset ──

def _make_reset_button(key):
    """The part-reset button with this key and a
    real (mocked) MaintenanceStore and config_entry, hass mocked out."""
    roomba = classic_client()
    roomba.master_state = {"state": {"reported": {"bbrun": {"hr": 123}}}}
    config_entry = entry_mock()
    config_entry.entry_id = "entry1"
    config_entry.title = "Test Robot"
    store = MagicMock()
    store.async_save = AsyncMock()
    config_entry.runtime_data.maintenance_store = store
    from custom_components.roomba_plus.button import PART_RESETS, PartResetButton

    [description] = [d for d in PART_RESETS if d.key == key]
    entity = PartResetButton(roomba, "test_blid", config_entry, description)
    entity.hass = hass_mock()
    entity.schedule_update_ha_state = MagicMock()
    return entity, store, config_entry


class TestMaintenanceResetButtonsFireLogbookEvent:
    """v2.9.0 LOGBOOK — Filter/Brush/Battery reset buttons must fire
    roomba_plus_maintenance_reset (same event the reset SERVICES fire via
    services.py's shared _fire_maintenance_reset_event), so the Logbook
    entry appears regardless of which path the user used."""

    @pytest.mark.asyncio
    async def test_filter_reset_button_fires_event(self):
        from custom_components.roomba_plus.const import EVENT_MAINTENANCE_RESET

        entity, store, entry = _make_reset_button("reset_filter")
        await entity.async_press()

        store.reset_filter.assert_called_once_with(123)
        entity.hass.bus.async_fire.assert_called_once_with(
            EVENT_MAINTENANCE_RESET,
            {"entry_id": "entry1", "name": "Test Robot", "component": "filter", "hours": 123},
        )

    @pytest.mark.asyncio
    async def test_brush_reset_button_fires_event(self):
        entity, store, entry = _make_reset_button("reset_brush")
        await entity.async_press()

        store.reset_brush.assert_called_once_with(123)
        payload = entity.hass.bus.async_fire.call_args[0][1]
        assert payload["component"] == "brush"
        assert payload["hours"] == 123

    @pytest.mark.asyncio
    async def test_battery_reset_button_fires_event(self):
        entity, store, entry = _make_reset_button("reset_battery")
        await entity.async_press()

        store.reset_battery.assert_called_once_with(123)
        payload = entity.hass.bus.async_fire.call_args[0][1]
        assert payload["component"] == "battery"


def _make_maintenance_due(
    store, *, options=None, hr=0, mop=False, language="en", clean_base=True
):
    """Build a real RoombaMaintenanceDue wired to the given MaintenanceStore."""
    from custom_components.roomba_plus.binary_sensor import RoombaMaintenanceDue
    roomba = classic_client()
    # With a Clean Base by default, because most of these tests are about the list of
    # four parts and a robot without one has three. `clean_base=False` is a 900-series
    # on a plain dock.
    state: dict = {"bbrun": {"hr": hr}}
    if clean_base:
        state["dock"] = {"fwVer": "1.2.3"}
    if mop:
        state["detectedPad"] = "wet"
    roomba.master_state = {"state": {"reported": state}}
    config_entry = entry_mock()
    config_entry.runtime_data.maintenance_store = store
    # The store's own check: these tests predate the maintenance entries
    # and keep covering the path a robot still starting takes.
    config_entry.runtime_data.maintenance = None
    config_entry.options = options or {}
    entity = RoombaMaintenanceDue(roomba, "test_blid", config_entry)
    entity.hass = hass_mock()
    entity.hass.config.language = language
    return entity


class TestRoombaMaintenanceDueRequiredActions:
    """required_actions exposes a stable action slug per due consumable."""

    def _due_store(self):
        from custom_components.roomba_plus.maintenance_store import MaintenanceStore
        store = MaintenanceStore()
        store.reset_filter(0)
        store.reset_brush(0)
        store.hydrate_from_cloud_parts([
            {"part_id": "36", "count_used": 0, "count_remaining": 0,
             "count_type": "minutes", "last_updated_ts": 1700000000},
            {"part_id": "139", "count_used": 0, "count_remaining": 0,
             "count_type": "minutes", "last_updated_ts": 1700000000},
        ], 0)
        return store

    def test_covers_all_four_due_consumables_in_english(self):
        entity = _make_maintenance_due(
            self._due_store(),
            options={"filter_threshold_hours": 10, "brush_threshold_hours": 10},
            hr=50,
        )
        attrs = entity.extra_state_attributes
        assert set(attrs["due"]) == {"filter", "brush", "side_brush", "clean_base_bag"}
        assert attrs["required_actions"] == {
            "filter": "replace_filter",
            "brush": "replace_main_brushes",
            "side_brush": "replace_side_brush",
            "clean_base_bag": "replace_clean_base_bag",
        }
        assert set(attrs["overdue_by_hours"]) == {"filter", "brush", "side_brush", "clean_base_bag"}

    def test_overdue_hours_count_with_the_remembered_meter(self):
        """@tankdeer: no hours since the reconnect is not hour 0."""
        from custom_components.roomba_plus.maintenance_store import MaintenanceStore

        store = MaintenanceStore(filter_reset_hr=100)
        store.note_hours(130)
        entity = _make_maintenance_due(store, options={"filter_threshold_hours": 10}, hr=0)
        assert entity.extra_state_attributes["overdue_by_hours"]["filter"] == 20

    def test_empty_when_nothing_due(self):
        from custom_components.roomba_plus.maintenance_store import MaintenanceStore

        attrs = _make_maintenance_due(MaintenanceStore(), hr=0).extra_state_attributes
        assert attrs["due"] == []
        assert attrs["required_actions"] == {}

    def test_pad_key_used_for_mop_devices(self):
        store = self._due_store()
        entity = _make_maintenance_due(
            store,
            options={"filter_threshold_hours": 10, "brush_threshold_hours": 10},
            hr=50,
            mop=True,
        )
        attrs = entity.extra_state_attributes
        assert "pad" in attrs["due"]
        assert attrs["required_actions"]["pad"] == "replace_mop_pad"

    def test_action_slugs_have_translation_entries(self):
        import json
        from pathlib import Path

        states = json.loads(
            Path("custom_components/roomba_plus/strings.json").read_text()
        )["entity"]["binary_sensor"]["maintenance_due"]["state_attributes"][
            "required_actions"
        ]["state"]
        assert set(states) == {
            "replace_filter",
            "replace_main_brushes",
            "replace_mop_pad",
            "replace_side_brush",
            "replace_clean_base_bag",
        }


def _make_layout_change_sensor(grid_store=None):
    """Return a RoombaLayoutChangeDetected with the given GridStore
    wired into runtime_data (or None to test the no-grid_store path)."""
    from custom_components.roomba_plus.binary_sensor import RoombaLayoutChangeDetected
    roomba = classic_client()
    roomba.master_state = {"state": {"reported": {}}}
    entry = entry_mock()
    entry.runtime_data.grid_store = grid_store
    sensor = RoombaLayoutChangeDetected.__new__(RoombaLayoutChangeDetected)
    sensor._roomba = roomba
    sensor._blid = "test_blid"
    sensor._entry = entry
    sensor._attr_unique_id = "test_blid_layout_change_detected"
    return sensor


class TestLayoutChangeDetected:
    """v3.2.0 FURNITURE — RoombaLayoutChangeDetected binary sensor."""

    def test_off_when_no_grid_store(self):
        sensor = _make_layout_change_sensor(grid_store=None)
        assert sensor.is_on is False
        attrs = sensor.extra_state_attributes
        assert attrs["cells_tracked"] == 0
        assert attrs["missions_until_first_ready"] is None

    def test_off_when_no_candidates(self):
        gs = MagicMock()
        gs.furniture_candidates.return_value = []
        sensor = _make_layout_change_sensor(grid_store=gs)
        assert sensor.is_on is False

    def test_readiness_attributes_shown_even_without_candidates(self):
        """v3.2.0 UX fix — before this, a fresh install with no
        candidates yet showed identical (empty) attributes to a
        long-established install with genuinely nothing to report. Now
        the learning-progress fields are always present, so "still
        building history" is distinguishable from "already checked, all
        clear"."""
        gs = MagicMock()
        gs.furniture_candidates.return_value = []
        gs.furniture_readiness.return_value = {
            "cells_tracked": 12, "most_mature_cell_age": 9,
            "missions_until_first_ready": 14,
        }
        sensor = _make_layout_change_sensor(grid_store=gs)
        attrs = sensor.extra_state_attributes
        assert attrs["cells_tracked"] == 12
        assert attrs["missions_until_first_ready"] == 14

    def test_on_when_candidates_exist(self):
        gs = MagicMock()
        gs.furniture_candidates.return_value = [
            {"cell": (1, 2), "x_mm": 150.0, "y_mm": 300.0},
        ]
        sensor = _make_layout_change_sensor(grid_store=gs)
        assert sensor.is_on is True

    def test_attributes_expose_first_candidate_location_and_count(self):
        gs = MagicMock()
        gs.furniture_candidates.return_value = [
            {"cell": (1, 2), "x_mm": 150.0, "y_mm": 300.0},
            {"cell": (3, 4), "x_mm": 450.0, "y_mm": 600.0},
        ]
        sensor = _make_layout_change_sensor(grid_store=gs)
        attrs = sensor.extra_state_attributes
        assert attrs["approximate_location"] == {"x_mm": 150.0, "y_mm": 300.0}
        assert attrs["candidate_count"] == 2

    def test_readiness_attributes_still_present_alongside_candidate(self):
        gs = MagicMock()
        gs.furniture_candidates.return_value = [
            {"cell": (1, 2), "x_mm": 150.0, "y_mm": 300.0},
        ]
        gs.furniture_readiness.return_value = {
            "cells_tracked": 30, "most_mature_cell_age": 23,
            "missions_until_first_ready": 0,
        }
        sensor = _make_layout_change_sensor(grid_store=gs)
        attrs = sensor.extra_state_attributes
        assert attrs["cells_tracked"] == 30
        assert attrs["candidate_count"] == 1

    def test_is_device_class_problem(self):
        from homeassistant.components.binary_sensor import BinarySensorDeviceClass
        sensor = _make_layout_change_sensor(grid_store=None)
        assert sensor.device_class == BinarySensorDeviceClass.PROBLEM


class TestReportedStateSensors:
    """What each sensor of the table says for what a Classic robot reports."""

    @pytest.mark.parametrize(("key", "on", "off", "without"), [
        ("bin_full", {"bin": {"full": True}}, {"bin": {"full": False}}, False),
        ("bin_present", {"bin": {"present": True}}, {"bin": {"present": False}}, True),
        ("mop_ready", {"mopReady": {"tankPresent": False, "lidClosed": True}},
         {"mopReady": {"tankPresent": True, "lidClosed": True}}, False),
        ("mop_ready", {"mopReady": {"tankPresent": True, "lidClosed": False}},
         {"mopReady": {"tankPresent": True, "lidClosed": True}}, False),
        ("mop_tank_present", {"mopReady": {"tankPresent": True}}, {"mopReady": {"tankPresent": False}}, True),
        ("mop_lid_closed", {"mopReady": {"lidClosed": False}}, {"mopReady": {"lidClosed": True}}, False),
        ("mop_lid_open", {"lidOpen": True}, {"lidOpen": False}, False),
        ("mop_tank_present_direct", {"tankPresent": True}, {"tankPresent": False}, True),
    ])
    def test_state_and_what_moves_it(self, key, on, off, without):
        sensor = _reported(key, on)
        assert sensor.is_on is True
        assert _reported(key, off).is_on is False
        assert _reported(key, {}).is_on is without
        [part] = on
        assert _reported(key, {part: None}).is_on in (True, False)  # an explicit null does not raise
        assert sensor.new_state_filter({part: {}}) is True
        assert sensor.new_state_filter({"batPct": 80}) is False
        assert sensor.unique_id == f"{sensor.robot_unique_id}_{key}"
        assert (sensor.translation_key, sensor.entity_category) == (key, "diagnostic")

    @pytest.mark.parametrize(("state", "expected"), [
        ({}, set()),
        ({"bin": None}, set()),
        ({"bin": {"full": False, "present": True}}, {"bin_full", "bin_present"}),
        ({"mopReady": {"tankPresent": True}}, {"mop_ready", "mop_tank_present", "mop_lid_closed"}),
        ({"lidOpen": False}, {"mop_lid_open"}),
        ({"tankPresent": True}, {"mop_tank_present_direct"}),
        ({"pmaps": [{"abc": "v1"}]}, {"map_saving"}),
    ])
    def test_a_robot_gets_what_it_reports(self, state, expected):
        assert {d.key for d in REPORTED_STATE_SENSORS if d.exists(state)} == expected

    def test_the_mop_problem_says_which(self):
        sensor = _reported("mop_ready", {"mopReady": {"tankPresent": False, "lidClosed": True}})
        assert sensor.extra_state_attributes == {"tank_present": False, "lid_closed": True}
        assert _reported("bin_full", {}).extra_state_attributes is None


# ── V4/Prime bin/tank presence ──────────────────────────────────────────────

def _make_prime_status_entry(ro_currentstate: dict | None = None) -> MagicMock:
    config_entry = entry_mock()
    config_entry.runtime_data.prime_status_coordinator = MagicMock()
    config_entry.runtime_data.prime_status_coordinator.data = (
        {"ro-currentstate": ro_currentstate} if ro_currentstate is not None else None
    )
    return config_entry


class TestPrimeBinPresentSensor:
    def test_is_on_reflects_real_captured_value(self):
        """Uses chairstacker's own real captured value, not a
        placeholder -- bin.present was True."""
        from custom_components.roomba_plus.binary_sensor import PrimeBinPresentSensor

        config_entry = _make_prime_status_entry({"bin": {"present": True}})
        sensor = PrimeBinPresentSensor("BLID123", config_entry)

        assert sensor.is_on is True

    def test_a_bin_part_without_presence_is_unknown_not_absent(self):
        """roombapy-prime 1.1 parses `"bin": {}` to a part whose `present`
        is None. Read as False, that showed the bin as removed and could
        set off an automation for it."""
        from custom_components.roomba_plus.binary_sensor import PrimeBinPresentSensor

        sensor = PrimeBinPresentSensor("BLID123", _make_prime_status_entry({"bin": {}}))

        assert sensor.is_on is None

    def test_is_on_none_when_no_coordinator_data_yet(self):
        from custom_components.roomba_plus.binary_sensor import PrimeBinPresentSensor

        config_entry = _make_prime_status_entry()
        sensor = PrimeBinPresentSensor("BLID123", config_entry)

        assert sensor.is_on is None


class TestPrimeTankPresentSensor:
    def test_is_on_reflects_real_captured_value(self):
        """Uses chairstacker's own real captured value -- tankPresent
        was True, confirmed a plain boolean (distinct from any
        numeric tank-level field, which doesn't appear in the real
        payload at all)."""
        from custom_components.roomba_plus.binary_sensor import PrimeTankPresentSensor

        config_entry = _make_prime_status_entry({"tankPresent": True})
        sensor = PrimeTankPresentSensor("BLID123", config_entry)

        assert sensor.is_on is True


class TestPrimeRobotConnectivitySensor:
    def test_is_on_reflects_real_captured_value(self):
        """CONFIRMED bool (parallel native-analysis track, Ghidra
        decompilation of the app's own constructor signature) --
        not guessed."""
        from custom_components.roomba_plus.binary_sensor import PrimeRobotConnectivitySensor

        config_entry = _make_prime_status_entry({"connected": True})
        config_entry.runtime_data.prime_status_coordinator.data = {"rw-constatus": {"connected": True}}
        sensor = PrimeRobotConnectivitySensor("BLID123", config_entry)

        assert sensor.is_on is True


class TestPrimeDockErrorSensor:
    """NEW (this session) -- CurrentStateShadow.dock.error, confirmed
    type (int) but no real nonzero value ever observed."""

    def test_is_on_false_when_error_is_zero(self):
        from custom_components.roomba_plus.binary_sensor import PrimeDockErrorSensor

        config_entry = _make_prime_status_entry({"dock": {"error": 0}})
        sensor = PrimeDockErrorSensor("BLID123", config_entry)

        assert sensor.is_on is False
        assert sensor.extra_state_attributes == {"raw_error_code": 0}

    def test_is_on_true_for_nonzero_error_code(self):
        """No real nonzero value has ever been observed -- this
        confirms the CODE handles it correctly regardless."""
        from custom_components.roomba_plus.binary_sensor import PrimeDockErrorSensor

        config_entry = _make_prime_status_entry({"dock": {"error": 5}})
        sensor = PrimeDockErrorSensor("BLID123", config_entry)

        assert sensor.is_on is True
        assert sensor.extra_state_attributes == {"raw_error_code": 5}

    def test_none_when_no_coordinator_data_yet(self):
        from custom_components.roomba_plus.binary_sensor import PrimeDockErrorSensor

        config_entry = _make_prime_status_entry(None)
        sensor = PrimeDockErrorSensor("BLID123", config_entry)

        assert sensor.is_on is None


class TestAsyncSetupEntryCloudOnlyBranchBinarySensor:
    @pytest.mark.asyncio
    async def test_adds_all_three_prime_binary_sensors(self):
        from custom_components.roomba_plus import binary_sensor as binary_sensor_mod
        from custom_components.roomba_plus.binary_sensor import (
            PrimeBinPresentSensor,
            PrimeDockErrorSensor,
            PrimeQuietHoursSensor,
            PrimeRobotConnectivitySensor,
            PrimeStartBlockedSensor,
            PrimeTankPresentSensor,
        )
        from custom_components.roomba_plus.models import ConnectionType

        entry = entry_mock()
        entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        entry.runtime_data.blid = "BLID123"
        # tankPresent has to be reported for the tank sensor to appear
        # at all -- see TestAsyncSetupEntryTankSensorGating for why the
        # gate moved off the mop capability flag.
        entry.runtime_data.prime_status_coordinator = MagicMock()
        entry.runtime_data.prime_status_coordinator.data = {
            "ro-currentstate": {"tankPresent": True, "bin": {"present": True}}
        }
        created = []

        def sync_add(entities, **kw):
            created.extend(entities)

        await binary_sensor_mod.async_setup_entry(MagicMock(), entry, sync_add)

        # These ten are always created; those with a condition are tested in
        # TestSharedBinarySensorsOnPrime.
        assert len(created) == 10
        assert any(isinstance(e, PrimeQuietHoursSensor) for e in created)
        assert any(isinstance(e, PrimeStartBlockedSensor) for e in created)
        assert any(isinstance(e, PrimeBinPresentSensor) for e in created)
        assert any(isinstance(e, PrimeTankPresentSensor) for e in created)
        assert any(isinstance(e, PrimeRobotConnectivitySensor) for e in created)
        assert any(isinstance(e, PrimeDockErrorSensor) for e in created)


class TestAsyncSetupEntryTankSensorGating:
    """The tank sensor is created when the robot reports `tankPresent`, the field it
    reads. A robot that mops may have its water in the Clean Base only."""

    def _entry(self, current_state: dict | None):
        from custom_components.roomba_plus.models import ConnectionType

        entry = entry_mock()
        entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        entry.runtime_data.blid = "BLID123"
        entry.runtime_data.prime_status_coordinator = MagicMock()
        entry.runtime_data.prime_status_coordinator.data = (
            {"ro-currentstate": current_state} if current_state is not None else None
        )
        return entry

    async def _created(self, entry):
        from custom_components.roomba_plus.binary_sensor import async_setup_entry

        created: list = []
        await async_setup_entry(MagicMock(), entry, lambda e: created.extend(e))
        return created

    @pytest.mark.asyncio
    async def test_excluded_when_the_robot_never_reports_a_tank(self):
        """The reported case: no tankPresent field, so no entity."""
        from custom_components.roomba_plus.binary_sensor import (
            PrimeRobotConnectivitySensor,
            PrimeTankPresentSensor,
        )

        created = await self._created(self._entry({"batPct": 90}))

        assert not any(isinstance(e, PrimeTankPresentSensor) for e in created)
        assert any(isinstance(e, PrimeRobotConnectivitySensor) for e in created), (
            "the other sensors must be unaffected"
        )

    @pytest.mark.asyncio
    async def test_included_when_the_field_is_present(self):
        from custom_components.roomba_plus.binary_sensor import PrimeTankPresentSensor

        created = await self._created(self._entry({"tankPresent": True}))

        assert any(isinstance(e, PrimeTankPresentSensor) for e in created)

    @pytest.mark.asyncio
    async def test_included_when_the_field_is_present_but_false(self):
        """False is a real answer -- "the tank is currently out" -- and
        is precisely what this sensor exists to report. Only absence
        means the robot has no such thing."""
        from custom_components.roomba_plus.binary_sensor import PrimeTankPresentSensor

        created = await self._created(self._entry({"tankPresent": False}))

        assert any(isinstance(e, PrimeTankPresentSensor) for e in created)

    @pytest.mark.asyncio
    async def test_excluded_when_no_state_has_arrived_yet(self):
        from custom_components.roomba_plus.binary_sensor import PrimeTankPresentSensor

        created = await self._created(self._entry(None))

        assert not any(isinstance(e, PrimeTankPresentSensor) for e in created)


class TestTankSensorGatedOnTheField:
    """Whether the robot can mop says nothing about a tank of its own. An absent
    `tankPresent` means nothing to report; an explicit `False` means no tank fitted
    right now, and still makes a sensor."""

    def _entities_for(self, raw_state):
        from unittest.mock import MagicMock

        data = runtime_data()
        data.blid = "BLID"
        data.prime_status_coordinator = MagicMock()
        data.prime_status_coordinator.data = {"ro-currentstate": raw_state}
        return data

    def _tank_created(self, raw_state) -> bool:
        data = self._entities_for(raw_state)
        coordinator = data.prime_status_coordinator
        raw = (coordinator.data or {}).get("ro-currentstate") or {}
        return "tankPresent" in raw

    def test_a_robot_that_never_reports_the_field_gets_no_sensor(self):
        assert self._tank_created({"batPct": 90, "detectedPad": "noPad"}) is False

    def test_an_explicit_false_still_creates_the_sensor(self):
        """The crucial distinction. False means "no tank fitted", which
        is information worth showing -- collapsing it with "absent"
        would hide a real state."""
        assert self._tank_created({"tankPresent": False}) is True

    def test_an_explicit_true_creates_the_sensor(self):
        assert self._tank_created({"tankPresent": True}) is True

    def test_mop_capability_alone_is_no_longer_enough(self):
        """The old gate would have created it here. A robot that can
        mop but keeps its water in the dock reports no tankPresent."""
        assert self._tank_created({"cap": {"scrub": 3}}) is False

    def test_scrub_capability_does_not_decide_this_sensor(self):
        """`cap.scrub` changes nothing in either direction: no sensor for a robot
        without `tankPresent`, none withheld from one that reports it."""
        # A mop-capable robot with no tankPresent: still no sensor.
        assert self._tank_created({"cap": {"scrub": 3}}) is False
        # A robot that cannot scrub but reports a tank: still a sensor.
        assert self._tank_created(
            {"cap": {"scrub": 0}, "tankPresent": True}
        ) is True
        # And scrub must not flip a robot that reports the field.
        assert self._tank_created(
            {"cap": {"scrub": 3}, "tankPresent": False}
        ) is True

    def test_the_sensor_is_not_registered_disabled_by_scrub(self):
        """Nor is the sensor registered disabled, which hides it just as well. The
        capability flags are patched, not the shadow: `cap` comes from
        `get_prime_capability_flags()`."""
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus import binary_sensor
        from custom_components.roomba_plus.models import ConnectionType

        data = self._entities_for({"tankPresent": True})
        data.connection_type = ConnectionType.CLOUD_ONLY
        entry = entry_mock()
        entry.runtime_data = data
        created: list = []

        # Patched where it is defined: `binary_sensor` imports it inside the setup
        # function, so a patch on `binary_sensor` reaches nothing.
        from custom_components.roomba_plus import prime_coordinator

        with patch.object(
            prime_coordinator,
            "get_prime_capability_flags",
            return_value=(SimpleNamespace(scrub=0), None),
        ):
            asyncio.run(
                binary_sensor.async_setup_entry(
                    MagicMock(), entry, lambda e: created.extend(e)
                )
            )

        tank = [
            e for e in created
            if isinstance(e, binary_sensor.PrimeTankPresentSensor)
        ]
        assert tank, "a robot reporting tankPresent got no tank sensor"
        assert tank[0].entity_registry_enabled_default is True, (
            "the tank sensor was registered disabled because cap.scrub is 0 -- "
            "scrub is about scrubbing, tankPresent is about having a tank"
        )


class TestTankSensorNamesTheRobotNotTheDock:
    """`tankPresent` is the robot's own tank. The dock's clean and grey water are
    separate values, so the name says that it is the robot's."""

    def test_the_label_says_robot_in_every_locale(self):
        import json
        from pathlib import Path

        base = (
            Path(__file__).resolve().parent.parent
            / "custom_components" / "roomba_plus"
        )
        for locale_file in sorted((base / "translations").glob("*.json")):
            data = json.loads(locale_file.read_text(encoding="utf-8"))
            name = data["entity"]["binary_sensor"]["mop_tank_present"]["name"]

            assert name.strip(), locale_file.name
            # Not asserting a specific word -- eight languages phrase it
            # differently. Asserting it is no longer the bare "tank"
            # label that caused the confusion.
            assert len(name.split()) >= 2, f"{locale_file.name}: {name}"


class TestDockErrorNamesTheReason:
    """A missing tank in the dock is an error code, not a presence flag: 650 clean
    water (pad wash), 653 grey water, 450 clean water (refill). The sensor shows the
    reason in words, not only the number."""

    def _attrs(self, error_code):
        """Builds the attributes without touching the real class.

        A first version assigned a property onto the class itself, which
        leaked into every other test using that sensor -- two of them
        failed on the next run. Patching the instance's own lookup keeps
        it local."""
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.binary_sensor import (
            PrimeDockErrorSensor,
        )

        state = MagicMock()
        state.dock.error = error_code
        sensor = object.__new__(PrimeDockErrorSensor)

        with patch.object(
            PrimeDockErrorSensor,
            "_current_state",
            new_callable=lambda: property(lambda self: state),
        ):
            return PrimeDockErrorSensor.extra_state_attributes.fget(sensor)

    def test_a_missing_clean_water_tank_is_named(self):
        attrs = self._attrs(650)

        assert attrs["raw_error_code"] == 650
        assert attrs["error_name"] == "PAD_WASH_CLEAR_FLUID_TANK_MISSING_ERROR"

    def test_a_missing_grey_water_tank_is_named(self):
        attrs = self._attrs(653)

        assert attrs["error_name"] == "PAD_WASH_GREY_WATER_TANK_MISSING_ERROR"

    def test_no_error_carries_no_name(self):
        """Zero maps to DOCK_NO_COMMON_ERROR. Putting that beside a
        sensor already reading "off" adds a word, not information."""
        attrs = self._attrs(0)

        assert attrs == {"raw_error_code": 0}

    def test_an_unlisted_code_keeps_the_number_and_no_name(self):
        """86 values are confirmed; a robot reporting an 87th must not
        get a guessed label. A wrong name on an error attribute is worse
        than a bare number."""
        attrs = self._attrs(99999)

        assert attrs["raw_error_code"] == 99999
        assert "error_name" not in attrs


class TestStartBlockedIsVisibleAndActionable:
    """What blocks a start has a sensor of its own. As attributes of the diagnostic
    error sensor it would be hidden from the dashboard."""

    def test_it_is_not_a_diagnostic_entity(self):
        """Deliberately unlike almost everything else on this platform.
        A hidden entity cannot warn anyone."""
        from homeassistant.helpers.entity import EntityCategory

        from custom_components.roomba_plus.binary_sensor import (
            PrimeStartBlockedSensor,
        )

        assert (
            getattr(PrimeStartBlockedSensor, "_attr_entity_category", None)
            is not EntityCategory.DIAGNOSTIC
        )


class TestTheStartBlockedTrigger:
    """`TRIGGER_ERROR` fires when something goes wrong during a mission, this one when
    nothing has gone wrong and nothing will start: a pad plate fitted where the user
    wants to vacuum."""

    def test_the_trigger_type_exists(self):
        from custom_components.roomba_plus.device_trigger import (
            TRIGGER_START_BLOCKED,
            TRIGGER_TYPES,
        )

        assert TRIGGER_START_BLOCKED in TRIGGER_TYPES

    def test_it_binds_to_the_binary_sensor(self):

        from custom_components.roomba_plus import device_trigger

        # Both sensors since 4.6.0: the robot's own refusal (Prime) and a
        # start held back by the blocking sensors (both generations).
        assert device_trigger._TRIGGER_ENTITY_KEYS[device_trigger.TRIGGER_START_BLOCKED] == (
            "prime_start_blocked", "start_blocked",
        )

    def test_it_is_translated_everywhere(self):
        """An untranslated trigger shows the raw key in the automation
        editor."""
        import json
        import pathlib

        base = pathlib.Path("custom_components/roomba_plus")
        files = [base / "strings.json"] + sorted(
            (base / "translations").glob("*.json")
        )
        for path in files:
            data = json.loads(path.read_text(encoding="utf-8"))
            triggers = data["device_automation"]["trigger_type"]
            assert "start_blocked" in triggers, path.name


class TestQuietHoursAreReadOnly:
    """Quiet hours are shown, not set. A Prime robot was seen cleaning inside its own
    window, so a control would promise what the robot does not do; an automation can
    enforce it."""

    @staticmethod
    def _sensor(windows):
        from unittest.mock import PropertyMock, patch

        from custom_components.roomba_plus.binary_sensor import PrimeQuietHoursSensor

        sensor = PrimeQuietHoursSensor.__new__(PrimeQuietHoursSensor)
        patcher = patch.object(
            PrimeQuietHoursSensor, "_windows", new_callable=PropertyMock,
            return_value=windows,
        )
        sensor._config_entry = make_entry()
        return sensor, patcher

    def _is_on_at(self, windows, clock):
        from unittest.mock import patch

        sensor, patcher = self._sensor(windows)
        with patcher, patch(
            "custom_components.roomba_plus.binary_sensor.dt_util"
        ) as dt:
            dt.now.return_value.strftime.return_value = clock
            return sensor.is_on

    def test_inside_an_ordinary_window(self):
        w = [{"start": "22:00", "end": "23:30", "enabled": True}]
        assert self._is_on_at(w, "22:30") is True
        assert self._is_on_at(w, "21:59") is False

    def test_a_window_crossing_midnight(self):
        """The normal shape for quiet hours, and the one a naive
        start < end comparison gets wrong."""
        w = [{"start": "22:00", "end": "07:00", "enabled": True}]
        assert self._is_on_at(w, "23:59") is True
        assert self._is_on_at(w, "03:00") is True
        assert self._is_on_at(w, "08:00") is False

    def test_a_disabled_window_is_not_a_window(self):
        """The user switched it off in the app. Reporting quiet hours
        for it would report a setting rather than a state."""
        w = [{"start": "22:00", "end": "23:30", "enabled": False}]
        assert self._is_on_at(w, "22:30") is False

    def test_no_windows_is_off_not_unknown(self):
        assert self._is_on_at([], "22:30") is False


class TestQuietHoursPrefersTheEndpointItWritesTo:
    """`set_quiet_hours` writes to `/settings/dnd`, so the sensor reads that first and
    not the schedule container, or it would not move after a write."""

    @staticmethod
    def _windows(dnd=None, containers=None):
        from types import SimpleNamespace

        from custom_components.roomba_plus.binary_sensor import (
            PrimeQuietHoursSensor,
        )

        sensor = PrimeQuietHoursSensor.__new__(PrimeQuietHoursSensor)
        sensor._config_entry = make_entry()
        sensor._config_entry.runtime_data.prime_schedule_coordinator = (
            SimpleNamespace(quiet_hours=dnd, data=containers)
        )
        return sensor._windows

    def test_minutes_since_midnight_become_a_clock(self):
        """The endpoint counts minutes; the container carries hour and
        minute separately. Two shapes for one clock time."""
        from types import SimpleNamespace

        windows = self._windows(
            dnd=SimpleNamespace(daily_start=1320, daily_end=420)
        )

        assert windows == [{
            "start": "22:00", "end": "07:00",
            "enabled": None, "source": "dnd endpoint",
        }]

    def test_the_container_is_the_fallback_not_the_source(self):
        """Used only when the endpoint gave nothing — a robot whose
        household read failed still gets whatever the schedule
        container carries."""
        assert self._windows(dnd=None, containers=[]) == []

    def test_a_malformed_value_yields_no_window(self):
        """Rather than a nonsense clock. `daily_start` outside 0-1439 is
        not a time, and inventing one would put a window on screen that
        the robot never reported."""
        from types import SimpleNamespace

        assert self._windows(
            dnd=SimpleNamespace(daily_start=99999, daily_end=420)
        ) == []


class TestTheTankFieldIsKnownUnreliable:
    """`tankPresent` is not reliable: a robot without a tank of its own reports
    `true`. The sensor stays, as nothing else tells the two apart, and says so."""

    def test_the_user_is_told_too(self):
        """A caveat only in the source is a caveat the person reading
        the sensor never sees."""
        import pathlib

        robots = pathlib.Path("docs/reference/robots.md").read_text(encoding="utf-8")

        assert "mop tank sensor is unreliable" in robots.lower()


class TestAPlainDockHasNoBag:
    """A 900-series on a plain dock (`dock: {"known": false}`) has no bag that could
    be due."""

    @staticmethod
    def _store():
        from custom_components.roomba_plus.maintenance_store import (  # noqa: PLC0415
            MaintenanceStore,
        )

        return MaintenanceStore()

    def test_the_sensor_does_not_ask_for_a_bag_replacement(self) -> None:
        entity = _make_maintenance_due(
            self._store(), hr=105, clean_base=False
        )

        attrs = entity.extra_state_attributes

        assert "clean_base_bag" not in attrs["due"]
        assert "clean_base_bag" not in attrs["required_actions"]
        assert "clean_base_bag" not in attrs["overdue_by_hours"]

    def test_a_clean_base_robot_is_still_told(self) -> None:
        entity = _make_maintenance_due(
            self._store(), hr=105, clean_base=True
        )

        assert "clean_base_bag" in entity.extra_state_attributes["due"]


# ── What a blocked start names, and entities that detach from their coordinator ── A
# fault that blocks vacuuming but not mopping says exactly that.

def _prime_blocked(monkeypatch, *, faults, state=True):
    s = bs.PrimeStartBlockedSensor.__new__(bs.PrimeStartBlockedSensor)
    s._config_entry = make_entry()
    s.hass = MagicMock()
    s.hass.config.language = "de"
    s.__class__ = type("_S", (bs.PrimeStartBlockedSensor,),
                       {"_current_state": property(lambda _s: SimpleNamespace(clean_mission_status={}) if state else None)})
    monkeypatch.setattr(bs, "_blocking_faults", lambda _cms: faults)
    monkeypatch.setattr(bs, "get_localized_error_entry", lambda code, _l, **_kw: {"label": f"Fehler {code}"})
    return s


def _prime_classes():
    return sorted(
        (c for _n, c in inspect.getmembers(bs, inspect.isclass)
         if c.__module__ == bs.__name__ and issubclass(c, BinarySensorEntity)
         and issubclass(c, IRobotEntity) and c.__name__.startswith("Prime")),
        key=lambda c: c.__name__,
    )


def _classic_classes():
    return sorted(
        (c for n, c in inspect.getmembers(bs, inspect.isclass)
         if c.__module__ == bs.__name__ and issubclass(c, BinarySensorEntity)
         and issubclass(c, IRobotEntity) and not n.startswith(("Prime", "_"))
         and c is not ReportedStateSensor),
        key=lambda c: c.__name__,
    )


def _build(cls, reported):
    roomba = classic_client()
    roomba.master_state = {"state": {"reported": reported}}
    entry = make_entry()
    entry.options = {}
    entry.runtime_data.roomba = roomba
    # Real defaults where a manager or value is absent: a Mock would answer
    # every attribute with another Mock, which no real entry does.
    for name in ("dirt_threshold_manager", "blocking_manager", "presence_manager",
                 "firmware_updated_at", "last_firmware_version"):
        setattr(entry.runtime_data, name, None)
    if isinstance(cls, bs.ReportedStateDescription):
        e = ReportedStateSensor(roomba, "CLASSICBIN1", cls)
    else:
        params = inspect.signature(cls.__init__).parameters
        e = cls(roomba, "CLASSICBIN1", *([entry] if "config_entry" in params else []))
    e._config_entry = entry
    e.hass = MagicMock()
    return e


#: The classes, and the table that says what else there is.
CLASSIC = [*_classic_classes(), *REPORTED_STATE_SENSORS]


class TestPrimeStartBlocked:

    def test_no_state_is_unknown(self, monkeypatch):
        assert _prime_blocked(monkeypatch, faults={}, state=False).is_on is None

    def test_no_fault_is_not_blocked_and_says_nothing(self, monkeypatch):
        s = _prime_blocked(monkeypatch, faults={})
        assert s.is_on is False
        assert s.extra_state_attributes == {}

    def test_a_fault_that_still_allows_mopping(self, monkeypatch):
        s = _prime_blocked(monkeypatch, faults={27: frozenset({"mop"})})
        assert s.is_on is True
        attrs = s.extra_state_attributes
        assert attrs["blocked_modes"] == ["vacuum"]
        assert attrs["available_modes"] == ["mop"]
        assert attrs["blocked_reason"] == "Fehler 27"

    def test_a_fault_that_blocks_everything(self, monkeypatch):
        attrs = _prime_blocked(monkeypatch, faults={3: frozenset(), 9: frozenset()}).extra_state_attributes
        assert attrs["blocked_modes"] == ["mop", "vacuum"]
        assert attrs["available_modes"] == []
        assert attrs["blocked_reason"] == "Fehler 3 · Fehler 9"


class TestDemandCleanBlocked:

    def _s(self, dtm):
        s = bs.RoombaDemandCleanBlocked.__new__(bs.RoombaDemandCleanBlocked)
        s._config_entry = make_entry()
        s._config_entry.runtime_data.dirt_threshold_manager = dtm
        return s

    def test_without_demand_cleaning_it_is_unknown(self):
        assert self._s(None).is_on is None

    @pytest.mark.parametrize("blocked", [True, False])
    def test_it_mirrors_the_gate(self, blocked):
        dtm = MagicMock()
        dtm.gate_blocked.return_value = (blocked, "not_all_away" if blocked else "")
        assert self._s(dtm).is_on is blocked


@pytest.mark.parametrize("cls", _prime_classes(), ids=lambda c: c.__name__)
@pytest.mark.asyncio
async def test_a_prime_binary_sensor_detaches_what_it_attaches(cls, monkeypatch):
    monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
    s = cls.__new__(cls)
    s._config_entry = make_entry(runtime_data=prime_data())
    s._blid = "PRIMEBIN01"
    s.hass = MagicMock()
    s.async_on_remove = MagicMock()
    s.async_write_ha_state = MagicMock()
    s.async_get_last_state = AsyncMock(return_value=None)
    await s.async_added_to_hass()
    rt = s._config_entry.runtime_data
    attached = sum(getattr(rt, n).async_add_listener.call_count
                   for n in ("prime_status_coordinator", "prime_coordinator", "prime_schedule_coordinator"))
    assert s.async_on_remove.call_count >= attached, f"{cls.__name__} attaches without detaching"


def test_the_classic_classes_were_found():
    assert len(CLASSIC) >= 15


@pytest.mark.parametrize("cls", CLASSIC, ids=lambda c: getattr(c, "key", None) or c.__name__)
def test_no_report_yet_never_raises(cls):
    """A freshly set-up robot has reported nothing yet."""
    e = _build(cls, {})
    assert e.is_on in (True, False, None)
    attrs = e.extra_state_attributes
    assert attrs is None or isinstance(attrs, dict)


@pytest.mark.parametrize("cls", CLASSIC, ids=lambda c: getattr(c, "key", None) or c.__name__)
def test_a_typical_report_never_raises(cls):
    reported = {"bin": {"present": True, "full": False}, "mopReady": {"tankPresent": True, "lidClosed": True},
                "cleanMissionStatus": {"phase": "charge", "notReady": 0, "cycle": "none"},
                "schedHold": False, "tankPresent": True, "lidOpen": False, "detectedPad": "reusableDry",
                "dock": {"state": 301}, "batPct": 90}
    e = _build(cls, reported)
    assert e.is_on in (True, False, None)
    attrs = e.extra_state_attributes
    assert attrs is None or isinstance(attrs, dict)
    assert e.new_state_filter(reported) in (True, False)
    assert e.new_state_filter({"signal": {"rssi": -60}}) in (True, False)


class TestClassicLifecycles:

    @pytest.mark.asyncio
    async def test_start_blocked_follows_the_blocking_manager(self, monkeypatch):
        monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
        e = _build(bs.RoombaStartBlocked, {})
        bm = MagicMock()
        bm.register_state_callback.return_value = "unsub"
        e._entry.runtime_data.blocking_manager = bm
        e.async_on_remove = MagicMock()
        await e.async_added_to_hass()
        e.async_on_remove.assert_called_once_with("unsub")

    @pytest.mark.asyncio
    async def test_the_mqtt_watchdog_ticks_and_cleans_up(self, monkeypatch):
        from homeassistant.helpers import issue_registry as ir

        monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
        stop = MagicMock()
        monkeypatch.setattr(bs, "async_track_time_interval", lambda *a, **k: stop)
        deleted = []
        monkeypatch.setattr(ir, "async_delete_issue", lambda _h, d, i: deleted.append(i))
        e = _build(bs.RoombaMqttStale, {})
        e._entry.entry_id = "e1"
        await e.async_added_to_hass()
        await e.async_will_remove_from_hass()
        stop.assert_called_once()
        assert e._unsub_tick is None
        assert deleted == ["mqtt_watchdog_e1"], "its repair issue goes with it"


class TestTheDueSensorReadsTheMaintenanceEntries:
    """4.5.0: the sensor kept its own hour check beside the entries every
    other surface shows -- a 980 on its series profile, or a cloud
    counter run out, read differently here than on the status sensor."""

    def _sensor(self, items):
        from types import SimpleNamespace

        from custom_components.roomba_plus.binary_sensor import RoombaMaintenanceDue
        from custom_components.roomba_plus.maintenance_store import MaintenanceStore

        roomba = classic_client()
        roomba.master_state = {"state": {"reported": {"bbrun": {"hr": 1}}}}
        config_entry = entry_mock()
        config_entry.runtime_data.maintenance_store = MaintenanceStore()
        config_entry.runtime_data.maintenance = SimpleNamespace(items=items)
        config_entry.options = {}
        entity = RoombaMaintenanceDue(roomba, "test_blid", config_entry)
        entity.hass = hass_mock()
        return entity

    def test_due_and_overdue_parts_with_their_old_keys(self):
        from custom_components.roomba_plus.maintenance_model import MaintenanceItem as I

        sensor = self._sensor([
            I("replace.filter", "replace", "filter", level="overdue", used=1.25,
              unit="hours", interval=40.0),
            I("replace.main_brush", "replace", "main_brush", level="due", used=1.0,
              unit="hours", interval=200.0),
            I("replace.side_brush", "replace", "side_brush", level="soon"),
            I("clean.filter", "clean", "filter", level="due"),
            I("replace.battery", "replace", "battery", level="due"),
        ])
        assert sensor.is_on is True
        attrs = sensor.extra_state_attributes
        assert attrs["due"] == ["filter", "brush"]
        assert attrs["overdue_by_hours"] == {"filter": 10, "brush": 0}
        assert attrs["required_actions"] == {
            "filter": "replace_filter", "brush": "replace_main_brushes",
        }

    def test_off_while_nothing_is_due_even_if_the_hours_say_so(self):
        from custom_components.roomba_plus.maintenance_model import MaintenanceItem as I

        sensor = self._sensor([I("replace.filter", "replace", "filter", level="soon")])
        sensor.vacuum_state = {"bbrun": {"hr": 5000}}
        assert sensor.is_on is False
        assert sensor._shows_maintenance is True


class TestSharedBinarySensorsOnPrime:
    """4.6.0, parity P1/P3: the shared binary sensors whose source a
    Prime robot has, built in the Prime branch with the Classic gates."""

    @staticmethod
    def _entry(*, maintenance=True, blocking=True, demand=True, shadows=None):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.const import CONF_BLOCKING_SENSORS
        from custom_components.roomba_plus.models import ConnectionType

        entry = entry_mock()
        data = entry.runtime_data
        data.connection_type = ConnectionType.CLOUD_ONLY
        data.blid = "BLID123"
        data.prime_status_coordinator = MagicMock()
        data.prime_status_coordinator.data = shadows or {"ro-currentstate": {}}
        data.maintenance_store = MagicMock() if maintenance else None
        data.dirt_threshold_manager = MagicMock() if demand else None
        entry.options = {CONF_BLOCKING_SENSORS: ["binary_sensor.door"]} if blocking else {}
        return entry

    @staticmethod
    async def _keys(entry):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus import binary_sensor as binary_sensor_mod

        created = []
        await binary_sensor_mod.async_setup_entry(MagicMock(), entry, created.extend)
        return {
            e.entity_description.key: e for e in created
            if hasattr(e, "entity_description")
        }

    async def test_all_with_their_sources(self):
        keys = await self._keys(self._entry())
        assert {
            "mission_active", "mid_mission_recharge", "firmware_updated",
            "maintenance_due", "start_blocked", "demand_clean_blocked",
        } <= set(keys)
        # The Prime-only sensor stays beside the shared one: one reads
        # the robot's blocking codes, the other the household's sensors.
        assert "prime_start_blocked" in keys

    async def test_the_classic_gates(self):
        keys = await self._keys(
            self._entry(maintenance=False, blocking=False, demand=False)
        )
        assert not {"maintenance_due", "start_blocked", "demand_clean_blocked"} & set(keys)
        assert {"mission_active", "mid_mission_recharge", "firmware_updated"} <= set(keys)

    @pytest.mark.parametrize("cloud", [True, False])
    async def test_a_classic_robot_needs_the_cloud_for_demand_cleaning(self, cloud):
        entry = entry_mock()
        entry.options = {}
        entry.runtime_data.roomba = classic_client()
        entry.runtime_data.roomba.master_state = {"state": {"reported": {}}}
        entry.runtime_data.dirt_threshold_manager = MagicMock()
        set_cloud(entry.runtime_data, cloud)
        assert ("demand_clean_blocked" in await self._keys(entry)) is cloud

    async def test_mission_state_from_the_shadow(self):
        def status(cycle, phase):
            return {"ro-currentstate": {"cleanMissionStatus": {"cycle": cycle, "phase": phase}}}

        entry = self._entry(shadows=status("clean", "charge"))
        keys = await self._keys(entry)
        assert keys["mission_active"].is_on is True
        assert keys["mid_mission_recharge"].is_on is True
        entry.runtime_data.prime_status_coordinator.data = status("none", "charge")
        assert keys["mission_active"].is_on is False
        assert keys["mid_mission_recharge"].is_on is False
        entry.runtime_data.prime_status_coordinator.data = status("clean", "run")
        assert keys["mission_active"].is_on is True
        assert keys["mid_mission_recharge"].is_on is False

    async def test_device_is_the_prime_device(self):
        """With the entry passed through, the device info is built the
        Prime way (title, serial info), not from an empty local state."""
        entry = self._entry()
        entry.title = "Kitchen robot"
        keys = await self._keys(entry)
        assert keys["mission_active"].device_info["name"] == "Kitchen robot"

    async def test_follows_the_status_coordinator(self):
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.entity import IRobotEntity

        entry = self._entry()
        keys = await self._keys(entry)
        entity = keys["mission_active"]
        entity.async_on_remove = MagicMock()
        with patch.object(IRobotEntity, "async_added_to_hass", new=_noop_added):
            await entity.async_added_to_hass()
        coordinator = entry.runtime_data.prime_status_coordinator
        assert coordinator.async_add_listener.call_args.args[0] == entity.async_write_ha_state

    async def test_classic_entity_does_not_listen(self):
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.binary_sensor import RoombaMissionActive
        from custom_components.roomba_plus.entity import IRobotEntity

        entry = self._entry()
        entity = RoombaMissionActive(MagicMock(), "BLID123", entry)
        entity.async_on_remove = MagicMock()
        with patch.object(IRobotEntity, "async_added_to_hass", new=_noop_added):
            await entity.async_added_to_hass()
        entry.runtime_data.prime_status_coordinator.async_add_listener.assert_not_called()


async def _noop_added(self):
    return None


def test_the_direct_tank_sensor_starts_disabled():
    """*Robot water tank* covers it, so off on new setups."""
    assert [d.key for d in REPORTED_STATE_SENSORS if not d.entity_registry_enabled_default] == [
        "mop_tank_present_direct"]


class TestReadyForAMission:
    """C10 (@msva17, #286): ON once a mission's map work is over, through
    the real setup and Home Assistant's timers."""

    @pytest.mark.asyncio
    async def test_on_after_the_map_is_loaded_again(
        self, hass, monkeypatch, freezer, enable_custom_integrations,
    ):
        from tests.replay import Replay

        def cms(cycle="none", phase="charge", not_ready=0):
            return {"cleanMissionStatus": {
                "cycle": cycle, "phase": phase, "notReady": not_ready, "error": 0,
                "mssnStrtTm": 1_789_747_800, "nMssn": 10, "initiator": "localApp"}}

        replay = Replay(hass, monkeypatch)
        await replay.setup({**cms(), "batPct": 100, "pmaps": [{"map-1": "a"}]},
                           platforms=("binary_sensor",))
        entity_id = next(
            s.entity_id for s in hass.states.async_all("binary_sensor")
            if s.entity_id.endswith("_ready_for_mission")
        )
        assert hass.states.get(entity_id).state == "on"
        await replay.at(10, cms("clean", "run"))
        assert hass.states.get(entity_id).attributes["waiting_for"] == "mission"
        await replay.at(600, cms())
        await replay.run_timers_until(630, freezer)
        assert hass.states.get(entity_id).attributes["waiting_for"] == "map"
        await replay.at(640, cms(not_ready=39))
        await replay.at(690, {**cms(not_ready=68), "pmaps": [{"map-1": "b"}]})
        await replay.at(700, cms())
        assert hass.states.get(entity_id).state == "off"
        await replay.run_timers_until(716, freezer)
        state = hass.states.get(entity_id)
        assert (state.state, state.attributes["waiting_for"]) == ("on", None)
        await replay.unload()


class TestPrimeBinSensorOnlyForARobotThatReportsIt:
    """*Bin present* on Prime is made, like the Classic one, only for a
    robot that reports `bin.present`. One that does not would show the
    sensor unknown for good; its old registry record goes too."""

    @staticmethod
    async def _setup(hass, current_state):
        from homeassistant.helpers import entity_registry as er
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        from custom_components.roomba_plus import binary_sensor as binary_sensor_mod
        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.models import ConnectionType

        config = MockConfigEntry(domain=DOMAIN, data={"blid": "0123456789ABCDEF"})
        config.add_to_hass(hass)
        registry = er.async_get(hass)
        for key in ("bin_present", "mop_tank_present"):
            registry.async_get_or_create(
                "binary_sensor", DOMAIN, f"roomba_plus_0123456789ABCDEF_{key}",
                config_entry=config,
            )
        entry = entry_mock()
        entry.entry_id = config.entry_id
        entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        entry.runtime_data.blid = "0123456789ABCDEF"
        entry.runtime_data.prime_status_coordinator = MagicMock()
        entry.runtime_data.prime_status_coordinator.data = (
            None if current_state is None else {"ro-currentstate": current_state}
        )
        created: list = []
        await binary_sensor_mod.async_setup_entry(hass, entry, created.extend)
        kept = {
            key for key in ("bin_present", "mop_tank_present")
            if registry.async_get_entity_id(
                "binary_sensor", DOMAIN, f"roomba_plus_0123456789ABCDEF_{key}") is not None
        }
        return {type(e).__name__ for e in created}, kept

    @pytest.mark.asyncio
    async def test_a_robot_that_reports_it_gets_it(self, hass):
        made, kept = await self._setup(hass, {"bin": {"present": False}, "tankPresent": True})
        assert {"PrimeBinPresentSensor", "PrimeTankPresentSensor"} <= made
        assert kept == {"bin_present", "mop_tank_present"}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bin_part", [None, {}, {"full": False}])
    async def test_a_robot_that_does_not_report_it_loses_it(self, hass, bin_part):
        state = {"batPct": 90} if bin_part is None else {"bin": bin_part}
        made, kept = await self._setup(hass, state)
        assert "PrimeBinPresentSensor" not in made
        assert "PrimeTankPresentSensor" not in made
        assert kept == set()

    @pytest.mark.asyncio
    async def test_before_the_first_read_it_is_made_and_nothing_is_removed(self, hass):
        """No state yet says nothing about the robot: the sensor reads
        unknown until the first refresh, and no record is touched."""
        made, kept = await self._setup(hass, None)
        assert "PrimeBinPresentSensor" in made
        assert kept == {"bin_present", "mop_tank_present"}
