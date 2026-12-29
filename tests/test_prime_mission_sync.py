"""Prime mission history, translated into MissionStore records."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from tests.conftest import close_entry_tasks, hass_mock
from tests.mission_records import record_of, records_of


def _entry(**kwargs):
    """A history entry. Every field absent unless named, because the
    absence handling is most of what matters here."""
    defaults = dict.fromkeys([
        "mission_id", "timestamp", "start_time", "duration_m",
        "square_feet_covered", "number_of_dirt_detects", "minutes_charging",
        "error_code", "done_code", "minutes_paused", "number_of_evacuations",
        "docked_at_start", "ended_on_dock", "coverage_strategy", "command",
    ])
    defaults.update(kwargs)
    obj = MagicMock()
    for key, value in defaults.items():
        setattr(obj, key, value)
    return obj


class TestFieldMapping:
    """MissionStore is the basis for mission statistics, dirt-spike and
    excessive-recharge detection, rolling means and cleaning intervals --
    around 30 sensor lookups. For Prime it has been empty since v4.0.0a0
    while the data was available over REST the whole time.

    The mapping is one-for-one, so most of the risk is in what happens
    to fields that are absent."""

    def _record(self, **kwargs):
        from custom_components.roomba_plus.prime_mission_sync import (
            prime_entry_to_record,
        )

        return prime_entry_to_record(_entry(
            mission_id="abc",
            timestamp=datetime(2026, 7, 28, 10, 0, tzinfo=timezone.utc),
            **kwargs,
        ))

    def test_the_classic_field_names_are_produced(self):
        """Consumers look for Classic's names, so the translation has to
        land on them rather than on Prime's."""
        record = self._record(
            duration_m=60, square_feet_covered=450,
            number_of_dirt_detects=12, minutes_charging=30,
        )

        assert record.duration_min == 60
        assert record.area_sqft == 450
        assert record.dirt == 12
        assert record.recharge_min == 30

    def test_absent_fields_stay_absent_rather_than_becoming_zero(self):
        """THE decision worth a test. A zero feeds the anomaly detectors
        a real-looking measurement, and "no dirt data" is not "no dirt".
        Consumers already handle missing keys, because Classic robots
        vary in what they report."""
        record = self._record()

        for key in ("duration_min", "area_sqft", "dirt", "recharge_min"):
            assert getattr(record, key) is None

    def test_a_zero_that_was_actually_reported_is_kept(self):
        """The other half: 0 dirt detects is a real result and must not
        be dropped as falsy."""
        record = self._record(number_of_dirt_detects=0, error_code=0)

        assert record.dirt == 0
        assert record.error_code == 0

    def test_ids_cannot_collide_with_classic_ones(self):
        """Classic ids are `m_<epoch>`. A shared config entry that ever
        changed connection type would otherwise mix two id schemes in
        one store."""
        assert self._record().id.startswith("p_")

    def test_command_becomes_the_classic_initiator_key(self):
        """`initiator` is what the schedule sensors read."""
        assert self._record(command="schedule").initiator == "schedule"


class TestResultMapping:
    """`result` drives different sensors depending on its value, so an
    unrecognised code must not be guessed into "completed"."""

    def _result(self, done_code):
        from custom_components.roomba_plus.prime_mission_sync import (
            prime_entry_to_record,
        )

        return prime_entry_to_record(_entry(
            mission_id="a",
            timestamp=datetime(2026, 7, 28, tzinfo=timezone.utc),
            done_code=done_code,
        )).result

    def test_known_codes(self):
        """REAL DoneCode VALUES. This used to assert `success`,
        `cancelled` and `failed` -- none of which a robot sends. The
        table was invented, the tests agreed with it, and
        @chairstacker's 128 missions all mapped to "unknown"."""
        assert self._result("ok") == "completed"
        assert self._result("cncl") == "cancelled"
        assert self._result("returnHomeEnd") == "completed"

    def test_case_is_ignored(self):
        assert self._result("OK") == "completed"

    def test_an_unknown_code_is_not_guessed(self):
        """"completed" and "cancelled" feed different statistics.
        Reporting "unknown" is visible; guessing is not."""
        assert self._result("something_new") == "unknown"
        assert self._result(None) == "unknown"


class TestTimestampNormalisation:
    """Entries have been seen carrying datetimes, epoch seconds and ISO
    strings across firmware versions."""

    def _record(self, timestamp):
        from custom_components.roomba_plus.prime_mission_sync import (
            prime_entry_to_record,
        )

        return prime_entry_to_record(_entry(mission_id="a", timestamp=timestamp))

    def test_a_datetime(self):
        record = self._record(datetime(2026, 7, 28, 10, 0, tzinfo=timezone.utc))

        assert record.ended_at.startswith("2026-07-28T10:00")

    def test_epoch_seconds(self):
        record = self._record(1785_000_000)

        assert record.ended_at.startswith("2026-")

    def test_an_iso_string_passes_through(self):
        assert self._record("2026-07-28T10:00:00+00:00").ended_at == (
            "2026-07-28T10:00:00+00:00"
        )

    def test_an_entry_with_no_end_time_is_rejected(self):
        """It would corrupt the interval statistics it feeds, and there
        is no way to place it in a rolling window."""
        assert self._record(None) is None

    def test_an_entry_with_no_id_is_rejected(self):
        """It would be re-appended on every poll."""
        from custom_components.roomba_plus.prime_mission_sync import (
            prime_entry_to_record,
        )

        assert prime_entry_to_record(_entry(
            timestamp=datetime(2026, 7, 28, tzinfo=timezone.utc)
        )) is None


class TestReconciliation:
    """The REST endpoint returns the whole recent history on every call,
    so this reconciles rather than appends.

    Classic never needed that: its trigger fires once per mission, from
    an MQTT phase transition. Appending blindly here would duplicate the
    entire history every six hours."""

    def _config_entry(self, history, existing=()):
        entry = MagicMock()
        entry.runtime_data.prime_rest.get_mission_history = AsyncMock(
            return_value=list(history)
        )
        store = MagicMock()
        # Known ids come from store.records now, not a date query.
        store.records = records_of([{"id": i} for i in existing])
        store.async_append = AsyncMock()
        entry.runtime_data.mission_store = store
        return entry, store

    def _hist(self, mission_id, day):
        return _entry(
            mission_id=mission_id,
            timestamp=datetime(2026, 7, day, tzinfo=timezone.utc),
            done_code="success",
        )

    @pytest.mark.asyncio
    async def test_new_missions_are_added(self):
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        entry, store = self._config_entry([self._hist("a", 27), self._hist("b", 28)])

        assert await async_sync_prime_missions(entry) == 2
        assert store.async_append.await_count == 2

    @pytest.mark.asyncio
    async def test_a_synced_mission_pairs_the_correlation_and_is_kept(self):
        """4.8-10: the sync pairs the start's snapshot with the mission's
        dirt detects and saves the profile store for it."""
        from custom_components.roomba_plus import prime_mission_sync as sync

        entry, store = self._config_entry([self._hist("a", 27)])
        store.async_append.return_value = True
        store.query.return_value = records_of([])
        profile = MagicMock()
        profile.update_mission_stats.return_value = False
        profile.async_save = AsyncMock()
        entry.runtime_data.robot_profile_store = profile
        with patch.object(sync.correlation, "pair_with_record", return_value=True) as pair:
            assert await sync.async_sync_prime_missions(entry) == 1
        pair.assert_called_once()
        profile.async_save.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_the_last_error_follows_the_sync(self):
        """4.6.0: a newly synced mission that ended in error is the robot's
        last error, before the entities re-read their stores."""
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        failed = _entry(
            mission_id="a", timestamp=datetime(2026, 7, 27, tzinfo=timezone.utc),
            done_code="stuck", error_code=48,
        )
        entry, store = self._config_entry([failed])
        store.async_append.side_effect = lambda record, *a, **k: store.records.append(record) or True
        entry.runtime_data.last_error_code = None
        assert await async_sync_prime_missions(entry) == 1
        assert entry.runtime_data.last_error_code == 48
        assert entry.runtime_data.last_error_at == store.records[-1].ended_at

    @pytest.mark.asyncio
    async def test_a_stored_mission_gets_its_command_fields(self):
        """4.6.0: a mission read again repairs the command fields stored
        before (initiator repr, no rooms asked for)."""
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        entry, store = self._config_entry([self._hist("a", 27)], existing=["p_a"])
        store.add_missing_room_data = MagicMock(return_value=False)
        store.add_missing_command_data = MagicMock(return_value=True)
        store.async_save = AsyncMock()
        await async_sync_prime_missions(entry)
        assert store.add_missing_command_data.call_args.args[0].id == "p_a"

    @pytest.mark.asyncio
    async def test_a_stored_unknown_result_is_refiled(self):
        """@jdapaetz2: a mission stored "unknown" takes the result of the
        same mission read again, so the code table applies to the
        history already stored."""
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        entry, store = self._config_entry([self._hist("a", 27)], existing=["p_a"])
        store.add_missing_room_data = MagicMock(return_value=False)
        store.add_missing_command_data = MagicMock(return_value=False)
        store.refile_unknown_result = MagicMock(return_value=True)
        store.async_save = AsyncMock()
        await async_sync_prime_missions(entry)
        assert store.refile_unknown_result.call_args.args[0].id == "p_a"
        store.async_save.assert_awaited()

    @pytest.mark.asyncio
    async def test_already_stored_missions_are_skipped(self):
        """The whole reason this is a reconciliation. Without it every
        poll would duplicate the history."""
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        entry, store = self._config_entry(
            [self._hist("a", 27), self._hist("b", 28)], existing=["p_a"]
        )

        assert await async_sync_prime_missions(entry) == 1
        assert store.async_append.await_args.args[0].id == "p_b"

    @pytest.mark.asyncio
    async def test_missions_are_appended_oldest_first(self):
        """Rolling statistics and interval tracking read the store in
        order, so inserting newest-first would skew them."""
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        entry, store = self._config_entry([self._hist("new", 28), self._hist("old", 26)])
        await async_sync_prime_missions(entry)

        ids = [call.args[0].id for call in store.async_append.await_args_list]
        assert ids == ["p_old", "p_new"]

    @pytest.mark.asyncio
    async def test_a_failing_endpoint_adds_nothing_and_does_not_raise(self):
        """It runs inside the parts coordinator: an exception here would
        take the consumable sensors down with it."""
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        entry, store = self._config_entry([])
        entry.runtime_data.prime_rest.get_mission_history = AsyncMock(
            side_effect=RuntimeError("boom")
        )

        assert await async_sync_prime_missions(entry) == 0
        store.async_append.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_store_means_no_work(self):
        """Reachable on a Classic entry, where prime_robot is None."""
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        entry = MagicMock()
        entry.runtime_data.mission_store = None

        assert await async_sync_prime_missions(entry) == 0


class TestFallbackMissionIdentity:
    """Prime Plus 416 history supplies nMssn without missionId (#237)."""

    @staticmethod
    def _payload(**overrides):
        return {
            "nMssn": 7,
            "startTime": 1786000000,
            "timestamp": 1786002400,
            "durationM": 40,
            "sqft": 300,
            "done": "ok",
            **overrides,
        }

    @staticmethod
    def _record(payload):
        from roombapy_prime.models.mission_history import parse_mission_history

        from custom_components.roomba_plus.prime_mission_sync import (
            prime_entry_to_record,
        )

        return prime_entry_to_record(parse_mission_history([payload])[0])

    async def test_raw_history_is_imported_once(self):
        from custom_components.roomba_plus.mission_store import MissionStore
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        store = MissionStore()
        entry = close_entry_tasks(MagicMock())
        entry.runtime_data.mission_store = store
        entry.runtime_data.robot_profile_store = None
        entry.runtime_data.prime_rest.get_mission_history = AsyncMock(
            return_value=[self._payload()]
        )

        with (
            patch.object(store, "async_save", new_callable=AsyncMock) as save,
            patch.object(store, "async_backfill_statistics", new_callable=AsyncMock),
            patch("custom_components.roomba_plus.prime_mission_sync.async_dispatcher_send"),
        ):
            assert await async_sync_prime_missions(entry) == 1
            assert await async_sync_prime_missions(entry) == 0
            save.assert_awaited_once()

        record, = store.records
        assert record.id == "p_nmssn_7_1786000000"
        assert record.duration_min == 40
        assert record.area_sqft == 300
        assert record.result == "completed"
        assert record.started_at == datetime.fromtimestamp(
            self._payload()["startTime"], tz=timezone.utc
        ).isoformat()

    def test_reused_counter_with_a_different_start_has_a_different_id(self):
        first = self._record(self._payload())
        second = self._record(
            self._payload(startTime=1786003000, timestamp=1786005400)
        )

        assert first.id != second.id

    def test_equivalent_start_times_have_the_same_id(self):
        start = datetime.fromtimestamp(self._payload()["startTime"], tz=timezone.utc)
        first = self._record(self._payload())
        offset_start = start.astimezone(timezone(timedelta(hours=2)))
        second = self._record(self._payload(startTime=offset_start.isoformat()))
        third = self._record(
            self._payload(startTime=start.replace(tzinfo=None).isoformat())
        )

        assert first.id == second.id == third.id

    def test_native_mission_id_keeps_its_existing_format(self):
        assert self._record(self._payload(missionId="native")).id == "p_native"

    @pytest.mark.parametrize(
        "overrides",
        [
            {"nMssn": None},
            {"nMssn": True},
            {"nMssn": -1},
            {"startTime": None},
            {"startTime": True},
            {"startTime": "invalid"},
            {"startTime": 10**30},
            {"timestamp": None},
        ],
    )
    def test_incomplete_fallback_identity_is_rejected(self, overrides):
        assert self._record(self._payload(**overrides)) is None


class TestMissionSensorsExistForPrime:
    """Filling MissionStore was only half the fix.

    The Prime branch of sensor.async_setup_entry returns before the
    mission sensors are created, so a filled store had nothing reading
    it. That is the third instance of the same shape in this project:
    PrimeMapImage was unreachable for a release because IMAGE was
    missing from PRIME_PLATFORMS, and CLEAN_AREA was advertised without
    the method supplying the room list.

    Working data that no entity consumes looks exactly like broken data
    from the outside, and is harder to diagnose because every individual
    piece tests fine."""

    _EXPECTED = {
        "area_cleaned_today",
        "last_mission",
        "last_mission_result",
        "last_mission_duration",
        "clean_streak",
        "consecutive_mission_anomalies",
        # 4.6.0, parity inventory P1
        "missions_last_30d",
        "completion_rate_30d",
        "last_mission_area",
        "last_error_code",
        "last_error_at",
        "last_error_zone",
        "presence_clean_opportunities_7d",
        "presence_clean_utilisation_7d",
        "next_likely_clean_window",
        # 4.8-7: Prime records carry stuck results since 4.6.3.
        "stuck_count_30d",
    }

    def test_the_expected_keys_are_wired(self):
        from custom_components.roomba_plus.sensor import _PRIME_MISSION_SENSOR_KEYS

        assert _PRIME_MISSION_SENSOR_KEYS == self._EXPECTED

    def test_every_wired_key_is_a_real_sensor_description(self):
        """A typo would silently create nothing at all -- the list
        comprehension filters on key, so an unmatched key vanishes."""
        from custom_components.roomba_plus.sensor import _PRIME_MISSION_SENSOR_KEYS
        from custom_components.roomba_plus.sensor_core import SENSORS

        known = {d.key for d in SENSORS}

        assert _PRIME_MISSION_SENSOR_KEYS <= known

    def test_area_cleaned_today_is_now_included(self):
        """It was excluded while its has_pose() gate looked like a real
        capability check. It is not: the gate exists because the
        600-series reports no square footage at all, and Prime does --
        area_sqft is in every mission record.

        Bypassing the gate for Prime is right; rewriting it for Classic
        would change behaviour for robots this was never about."""
        from custom_components.roomba_plus.sensor import _PRIME_MISSION_SENSOR_KEYS

        assert "area_cleaned_today" in _PRIME_MISSION_SENSOR_KEYS

    def test_zone_dependent_sensors_stay_out(self):
        """problem_zone reads zone data Prime has no equivalent for."""
        from custom_components.roomba_plus.sensor import _PRIME_MISSION_SENSOR_KEYS

        assert "problem_zone" not in _PRIME_MISSION_SENSOR_KEYS

    def test_no_sensors_when_neither_store_exists(self):
        """Reachable if store creation failed -- which it is allowed to,
        since both stores are enrichment rather than dependencies.

        Both have to be absent: the two sets are added independently, so
        a maintenance store surviving a failed mission store load still
        produces its own four sensors."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.sensor import _add_prime_mission_sensors

        data = MagicMock(
            mission_store=None, maintenance_store=None, mission_timer_store=None,
            prime_status_coordinator=None,
        )
        added = MagicMock()

        _add_prime_mission_sensors(data, MagicMock(), added)

        added.assert_not_called()

    def test_one_store_failing_does_not_cost_the_other_its_sensors(self):
        """The stores load independently, so a corrupt mission history
        must not also remove the maintenance dates."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.sensor import (
            _PRIME_MAINTENANCE_SENSOR_KEYS,
            _add_prime_mission_sensors,
        )

        data = MagicMock(
            mission_store=None,
            maintenance_store=MagicMock(),
            mission_timer_store=None,
            prime_status_coordinator=None,
            blid="B",
        )
        added = MagicMock()

        _add_prime_mission_sensors(data, MagicMock(), added)

        created = added.call_args.args[0]
        assert len(created) == len(_PRIME_MAINTENANCE_SENSOR_KEYS)

    def test_the_timer_store_adds_the_progress_sensor_on_its_own(self):
        """Three independent sources now, not two. Mission progress is
        its own entity class rather than a SENSORS entry, so it is easy
        to leave out of a set-based check."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.sensor import _add_prime_mission_sensors

        data = MagicMock(
            mission_store=None,
            maintenance_store=None,
            mission_timer_store=MagicMock(),
            prime_status_coordinator=None,
            blid="B",
        )
        added = MagicMock()

        _add_prime_mission_sensors(data, MagicMock(), added)

        # 3 since 4.6.0 (B5): current_room and estimated_end_time come
        # with mission_progress.
        assert len(added.call_args.args[0]) == 3

    def test_each_sensor_produces_a_value_from_a_prime_record(self):
        """The end-to-end property that matters: a record written by the
        Prime translation has to be readable by sensors written for
        Classic MQTT records."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.mission_store import MissionStore
        from custom_components.roomba_plus.sensor import _PRIME_MISSION_SENSOR_KEYS
        from custom_components.roomba_plus.sensor_core import SENSORS, RoombaSensor

        store = MissionStore()
        store._records = [record_of({
            "id": "p_abc",
            "started_at": "2026-07-28T09:00:00+00:00",
            "ended_at": "2026-07-28T10:00:00+00:00",
            "result": "completed",
            "duration_min": 60,
            "area_sqft": 450,
            "dirt": 12,
            "initiator": "schedule",
        })]
        entry = MagicMock()
        entry.runtime_data.mission_store = store
        entry.runtime_data.roomba = None
        entry.runtime_data.last_error_code = None
        entry.runtime_data.last_error_at = None
        entry.runtime_data.last_error_zone = None

        for description in SENSORS:
            if description.key not in _PRIME_MISSION_SENSOR_KEYS:
                continue
            sensor = object.__new__(RoombaSensor)
            sensor.entity_description = description
            sensor._config_entry = entry
            sensor.vacuum = None
            sensor.vacuum_state = {}
            # Must not raise, and must not be a MagicMock leaking through.
            value = sensor.native_value
            assert not isinstance(value, MagicMock), description.key


class TestRecordsAreActuallyPersisted:
    """`async_append` only mutates memory.

    Classic follows every append with its own `async_save`; this path had
    none, so the whole sync was lost on every restart. It would have
    looked like it worked, because the REST endpoint returns the same
    history again and the store refills -- until a mission aged out of
    the endpoint's window and vanished for good.

    Found by checking whether each newly wired store is ever written,
    rather than by anything failing."""

    def _entry(self, history):
        from unittest.mock import AsyncMock, MagicMock

        entry = MagicMock()
        entry.runtime_data.prime_rest.get_mission_history = AsyncMock(
            return_value=list(history)
        )
        entry.runtime_data.robot_profile_store = None
        store = MagicMock()
        store.query = MagicMock(return_value=[])
        store.async_append = AsyncMock()
        store.async_save = AsyncMock()
        entry.runtime_data.mission_store = store
        return entry, store

    def _hist(self, mission_id, day):
        from datetime import datetime, timezone
        from unittest.mock import MagicMock

        entry = MagicMock(
            mission_id=mission_id,
            timestamp=datetime(2026, 7, day, tzinfo=timezone.utc),
            done_code="success",
        )
        return entry

    @pytest.mark.asyncio
    async def test_new_records_are_saved_to_disk(self):
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        entry, store = self._entry([self._hist("a", 27)])

        await async_sync_prime_missions(entry)

        store.async_save.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_saved_once_not_once_per_record(self):
        """A first-run backfill of a hundred missions would otherwise be
        a hundred disk writes, on hardware that is commonly an SD card."""
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        entry, store = self._entry([self._hist(str(i), 20 + i) for i in range(5)])

        await async_sync_prime_missions(entry)

        assert store.async_append.await_count == 5
        assert store.async_save.await_count == 1

    @pytest.mark.asyncio
    async def test_nothing_new_means_no_write(self):
        """The steady state: six-hourly polls with no new missions must
        not rewrite the file."""
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        entry, store = self._entry([])

        await async_sync_prime_missions(entry)

        store.async_save.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_failed_save_does_not_lose_the_run(self):
        """Records stay in memory and the endpoint still has them, so
        the next poll retries. Raising here would take the parts
        coordinator down with it."""
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        entry, store = self._entry([self._hist("a", 27)])
        store.async_save.side_effect = OSError("disk full")

        assert await async_sync_prime_missions(entry) == 1


class TestConcurrentSyncsCannotDuplicate:
    """HA's DataUpdateCoordinator does not serialise its updates --
    verified against the installed version, which has no lock in
    _async_refresh. So a manual async_request_refresh() can overlap the
    six-hourly one.

    This function reads all known ids, then appends. Under overlap both
    runs see the same set and both append."""

    def test_a_lock_guards_the_read_then_append(self):
        import inspect

        import custom_components.roomba_plus.prime_mission_sync as mod

        source = inspect.getsource(mod.async_sync_prime_missions)

        assert "async with lock" in source

    def test_locks_are_per_config_entry(self):
        """Two robots on one Home Assistant must not serialise against
        each other -- each poll is a cloud round trip."""
        import asyncio

        from custom_components.roomba_plus.prime_mission_sync import _SYNC_LOCKS

        _SYNC_LOCKS.clear()
        _SYNC_LOCKS.setdefault("entry_a", asyncio.Lock())
        _SYNC_LOCKS.setdefault("entry_b", asyncio.Lock())

        assert _SYNC_LOCKS["entry_a"] is not _SYNC_LOCKS["entry_b"]


class TestLongTermStatisticsAreBackfilled:
    """HA long-term statistics, so a statistics graph card shows history
    rather than starting from the day the integration was installed.

    Classic has done this since v3.5.0. The Prime setup path did not
    inherit it, and the store's own docstring says duration and
    completion count work for all robots -- only the area series needs
    `area_sqft`, which the Prime translation supplies.

    THE ORDERING IS THE INTERESTING PART. Setup fires the backfill before
    any sync has run, so on a first install the store is empty at that
    moment and statistics stay blank until the next restart. So it runs
    again after records arrive."""

    def _entry(self, history):
        from unittest.mock import AsyncMock, MagicMock

        entry = MagicMock(title="Numero 5")
        entry.runtime_data.prime_rest.get_mission_history = AsyncMock(
            return_value=list(history)
        )
        entry.runtime_data.robot_profile_store = None
        store = MagicMock()
        store.query = MagicMock(return_value=[])
        store.async_append = AsyncMock()
        store.async_save = AsyncMock()
        store.async_backfill_statistics = AsyncMock()
        entry.runtime_data.mission_store = store
        from tests.conftest import close_entry_tasks

        close_entry_tasks(entry)
        return entry, store

    def _hist(self, mission_id, day):
        from datetime import datetime, timezone
        from unittest.mock import MagicMock

        return MagicMock(
            mission_id=mission_id,
            timestamp=datetime(2026, 7, day, tzinfo=timezone.utc),
            done_code="success",
        )

    @pytest.mark.asyncio
    async def test_the_backfill_runs_after_new_records_arrive(self):
        """The first-install case: setup's own backfill saw an empty
        store."""
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        entry, _store = self._entry([self._hist("a", 27)])

        await async_sync_prime_missions(entry)

        # On the entry (4.5.0): an unload waits for it rather than leaving
        # it running against an entry that is gone.
        entry.async_create_task.assert_called()
        assert entry.async_create_task.call_args.kwargs["name"] == (
            "roomba_plus_prime_statistics_backfill_after_sync"
        )
        entry.runtime_data.hass_ref.async_create_task.assert_not_called()

    @pytest.mark.asyncio
    async def test_no_backfill_when_nothing_was_added(self):
        """The steady state -- six-hourly polls with no new missions must
        not re-walk the history."""
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        entry, _store = self._entry([])

        await async_sync_prime_missions(entry)

        entry.async_create_task.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_failing_backfill_does_not_lose_the_records(self):
        """Statistics are a nice-to-have; the records are the point. The
        save must still happen."""
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        entry, store = self._entry([self._hist("a", 27)])
        entry.async_create_task.side_effect = RuntimeError("no")

        assert await async_sync_prime_missions(entry) == 1
        store.async_save.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_backfill_that_never_became_a_task_is_closed(self):
        """Otherwise it ends as "coroutine ... was never awaited"."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
        )

        entry, store = self._entry([self._hist("a", 27)])
        backfill = MagicMock()
        store.async_backfill_statistics = MagicMock(return_value=backfill)
        entry.async_create_task.side_effect = RuntimeError("no")

        await async_sync_prime_missions(entry)

        backfill.close.assert_called_once()


class TestPartsRefreshOnMissionEnd:
    """Consumable counters move only when the robot cleans, and the parts
    coordinator polls every six hours.

    A tester's mission ended at 06:08 and his four maintenance sensors
    showed unchanged values until 12:14, when he restarted Home
    Assistant. Six hours of stale data on values that changed once, at a
    moment the mission timeline tells us about.

    Polling faster would be the wrong fix -- a cloud request every few
    minutes for data that moves twice a day."""

    def _coordinator(self, report):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.prime_coordinator import PrimeCoordinator

        coordinator = object.__new__(PrimeCoordinator)
        coordinator.hass = hass_mock()
        coordinator.blid = "BLID"
        entry = MagicMock()
        parts = MagicMock(async_request_refresh=AsyncMock())
        entry.runtime_data.prime_parts_coordinator = parts
        close_entry_tasks(entry)
        coordinator.config_entry = entry
        coordinator.entry = entry
        return coordinator, parts, report

    def _report(self, *, fin_events=None, event_types=()):
        from unittest.mock import MagicMock

        return MagicMock(
            fin_events=fin_events,
            event=[MagicMock(event_type=t) for t in event_types],
        )

    def test_fin_events_trigger_a_refresh(self):
        from unittest.mock import MagicMock

        coordinator, _parts, report = self._coordinator(
            self._report(fin_events=[MagicMock()])
        )

        coordinator._request_parts_refresh_on_mission_end(report)

        coordinator.entry.async_create_task.assert_called_once()

    def test_a_fin_entry_in_the_general_list_triggers_a_refresh(self):
        """The delta can carry it either way depending on how it
        arrived."""
        coordinator, _parts, report = self._coordinator(
            self._report(event_types=("start", "travel", "fin"))
        )

        coordinator._request_parts_refresh_on_mission_end(report)

        coordinator.entry.async_create_task.assert_called_once()

    def test_a_mid_mission_event_does_not_trigger_a_refresh(self):
        """Every travel and room event would otherwise mean a cloud
        request -- the tester's single mission produced nine events."""
        coordinator, _parts, report = self._coordinator(
            self._report(event_types=("start", "reloc", "travel", "room"))
        )

        coordinator._request_parts_refresh_on_mission_end(report)

        coordinator.entry.async_create_task.assert_not_called()

    def test_evac_alone_does_not_trigger_a_refresh(self):
        """A self-emptying base can empty MID-mission and the robot
        carries on. The tester's timeline shows evac at 06:08:37 and fin
        at 06:08:56 -- two separate events, and only the second means the
        counters have settled."""
        coordinator, _parts, report = self._coordinator(
            self._report(event_types=("evac",))
        )

        coordinator._request_parts_refresh_on_mission_end(report)

        coordinator.entry.async_create_task.assert_not_called()

    def test_the_field_names_match_the_library_model(self):
        """A first draft read `report.events`, which does not exist. The
        getattr would have returned None silently and this would never
        have fired -- reproducing exactly the symptom it was written to
        fix, with no error anywhere."""
        import dataclasses
        import inspect

        from roombapy_prime.models import MissionTimelineReport

        from custom_components.roomba_plus.prime_coordinator import PrimeCoordinator

        fields = {f.name for f in dataclasses.fields(MissionTimelineReport)}
        source = inspect.getsource(
            PrimeCoordinator._request_parts_refresh_on_mission_end
        )

        assert '"fin_events"' in source
        assert "fin_events" in fields
        assert '"event"' in source
        assert "event" in fields

    def test_no_parts_coordinator_does_not_raise(self):
        """Reachable if parts setup failed -- the mission stream must not
        go down with it."""
        coordinator, _parts, report = self._coordinator(
            self._report(fin_events=[1])
        )
        coordinator.config_entry.runtime_data.prime_parts_coordinator = None

        coordinator._request_parts_refresh_on_mission_end(report)

        coordinator.entry.async_create_task.assert_not_called()


class TestRoomDataFromTheRealTimeline:
    """Per-room data from the mission timeline, in the shape the library
    actually delivers (4.2.21).

    THE OLD TESTS BUILT EVENTS WITH DATETIMES. roombapy-prime parses
    `ts`/`ets` as Unix-second integers in every release, and the old
    conversion called `.total_seconds()` on their difference -- an
    AttributeError, caught per event. Every Prime record went without
    room data; these tests passed throughout. Everything here goes
    through `MissionHistoryEntry.from_json`, the parser the sync uses.
    """

    #: Fields of a real Prime room event (@chairstacker's Combo, the
    #: live capture in roombapy-prime's own tests): `p2mapId`, integer
    #: `ts`. `ets`, `status` and the areas as the history carries them.
    P2MAP = "BLID-1758329350"

    @staticmethod
    def _record(fin_events, timestamp=1784484000):
        from roombapy_prime.models import MissionHistoryEntry

        from custom_components.roomba_plus.prime_mission_sync import (
            prime_entry_to_record,
        )

        entry = MissionHistoryEntry.from_json({
            "missionId": "M1",
            "timestamp": timestamp,
            "done": "ok",
            "timeline": {"finEvents": fin_events},
        })
        return prime_entry_to_record(entry)

    def _room(self, rid, ts, ets, status=0, pass_area=300, area=354):
        return {
            "type": "room", "ts": ts, "ets": ets,
            "room": {"rid": rid, "status": status, "passArea": pass_area,
                     "area": area, "p2mapId": self.P2MAP},
        }

    def test_the_real_captured_timeline_yields_its_rooms(self):
        """A real cloud mission (Braava m6, tests/fixtures): two rooms,
        233 s and 742 s, both finished. Classic and Prime histories come
        from the same cloud schema, which is why this capture serves."""
        import json
        from pathlib import Path

        data = json.loads(
            Path("tests/fixtures/roomba_plus_export_braava_m6.json").read_text()
        )
        events = data["timeline"]["finEvents"]
        end = max(ev.get("ets") or ev["ts"] for ev in events)

        record = self._record(events, timestamp=end)

        assert record.rooms_cleaned == ["10", "16"]
        assert record.room_durations_sec == {"10": 233.0, "16": 742.0}
        start = min(ev["ts"] for ev in events)
        assert record.room_ended_at["16"] == datetime.fromtimestamp(
            start + 1025, tz=timezone.utc
        ).isoformat()

    def test_a_skipped_room_is_not_cleaned_whatever_it_had_done(self):
        """4.9.1: room 4 skipped with half its floor done. It is left out,
        not cleaned, and its time teaches nothing. Room 5 was skipped in
        its second pass, after a finished one: cleaned."""
        record = self._record([
            self._room("4", 1784480000, 1784480300, status=7, pass_area=170),
            self._room("5", 1784480300, 1784480900, status=1),
            self._room("5", 1784480900, 1784481000, status=7, pass_area=20),
            self._room("6", 1784481000, 1784481600),
        ])
        assert record.skipped_rooms == ["4"]
        assert record.rooms_cleaned == ["5", "6"]
        assert set(record.room_durations_sec) == {"5", "6"}

    def test_the_rooms_in_order_with_their_times_for_the_mission_path(self):
        """4.6.0 (A4): the mission-path view answered 404 on every Prime
        robot. The record keeps each room entered, oldest first, in the
        Classic archive's shape; no positions."""
        record = self._record([
            self._room("16", 1784480600, 1784481300),
            self._room("10", 1784480000, 1784480600),
            {"type": "zone", "ts": 1784481400, "zone": {"zid": "7"}},
            {"type": "travel", "ts": 1784481300},
        ])
        assert record.room_visits == [
            {"rid": "10", "ts": 1784480000},
            {"rid": "16", "ts": 1784480600},
            {"rid": "7", "ts": 1784481400},
        ]

    def test_the_mission_number_is_kept(self):
        from roombapy_prime.models import MissionHistoryEntry

        from custom_components.roomba_plus.prime_mission_sync import prime_entry_to_record

        entry = MissionHistoryEntry.from_json({
            "missionId": "M2", "timestamp": 1784484000, "done": "ok", "nMssn": 57,
        })
        record = prime_entry_to_record(entry)
        assert record.number == 57
        assert record.room_visits is None

    def test_each_room_says_whether_its_time_counts(self):
        """B9 (4.6.0): the record keeps why a room taught nothing, and the
        durations are the rooms it accepts."""
        record = self._record([
            self._room("11", 1784483054, 1784483654),
            self._room("12", 1784483700, 1784483710),
        ])
        # Room 11 ends by its own `ets`, not at the next room's start.
        assert record.room_learning == [
            {"room_id": "11", "seconds": 600.0, "accepted": True, "reason": None},
            {"room_id": "12", "seconds": 10.0, "accepted": False, "reason": "too_short"},
        ]
        assert record.room_durations_sec == {"11": 600.0}

    def test_integer_seconds_are_measured(self):
        """The case that never worked: Prime fields, integer times."""
        record = self._record([self._room("11", 1784483054, 1784483654)])

        assert record.room_durations_sec == {"11": 600.0}
        assert record.rooms_cleaned == ["11"]

    def test_each_room_is_dated_by_its_own_end(self):
        """A multi-room mission: the kitchen is done long before the
        mission ends."""
        record = self._record([
            self._room("11", 1784483000, 1784483600),
            {"type": "travel", "ts": 1784483600, "ets": 1784483620},
            self._room("12", 1784483620, 1784484000),
        ])

        ended = record.room_ended_at
        assert ended["11"] < ended["12"]
        assert ended["11"] == datetime.fromtimestamp(
            1784483600, tz=timezone.utc
        ).isoformat()

    def test_revisits_accumulate_rather_than_overwrite(self):
        """A robot that leaves a room to empty its bin and comes back
        spent the sum of both visits there."""
        record = self._record([
            self._room("13", 1784483000, 1784483480),
            {"type": "evac", "ts": 1784483480, "ets": 1784483540},
            self._room("13", 1784483540, 1784483660),
        ])

        assert record.room_durations_sec == {"13": 600.0}

    def test_a_room_closed_without_cleaning_is_not_cleaned(self):
        """Classic's rule: no finished pass and no cleaned floor -- a
        room the user ended before the robot started on it. Its time
        still counts for nothing it does not claim."""
        record = self._record([self._room("14", 1784483000, 1784483060,
                                          status=5, pass_area=0)])

        assert record.rooms_cleaned == []
        assert record.room_ended_at is None
        # Nor does it teach the room time estimates a minute-long room.
        assert record.room_durations_sec is None

    def test_a_room_closed_at_the_end_with_cleaned_floor_counts(self):
        """The same rule the other way: force-closed (5) with floor
        cleaned counts, as the app shows it."""
        record = self._record([self._room("15", 1784483000, 1784483300,
                                          status=5, pass_area=200)])

        assert record.rooms_cleaned == ["15"]

    def test_a_doorway_strip_is_not_a_cleaned_room(self):
        """Finished, but only a sliver of the room (MIN_CLEANED_ROOM_SHARE)."""
        record = self._record([self._room("16", 1784483000, 1784483030,
                                          pass_area=5, area=354)])

        assert record.rooms_cleaned == []
        assert record.room_durations_sec is None

    def test_a_short_cleaned_visit_does_not_teach_the_estimates(self):
        """Under half a minute is not a room clean, as for Classic's
        learned times: the median would read a room as done on arrival."""
        record = self._record([self._room("17", 1784483000, 1784483020)])

        assert record.rooms_cleaned == ["17"]
        assert record.room_durations_sec is None

    def test_a_saved_zone_counts_like_a_room(self):
        """Prime's per-region sensors cover zones too (#84)."""
        record = self._record([{
            "type": "zone", "ts": 1784483000, "ets": 1784483300,
            "zone": {"zid": "100", "status": 0, "passArea": 40, "area": 50},
        }])

        assert record.rooms_cleaned == ["100"]
        assert record.room_durations_sec == {"100": 300.0}

    def test_no_region_events_leave_the_fields_out(self):
        """A whole-house run without room events says nothing about
        rooms; an empty list would claim "none were cleaned"."""
        record = self._record([{"type": "travel", "ts": 1784483000,
                                "ets": 1784483100}])

        assert record.rooms_cleaned is None
        assert record.room_durations_sec is None

    def test_datetimes_are_still_accepted(self):
        """No capture has them, but the conversion takes both."""
        from datetime import timedelta

        from custom_components.roomba_plus.prime_mission_sync import (
            prime_entry_to_record,
        )

        base = datetime(2026, 7, 30, 6, 0, tzinfo=timezone.utc)
        event = MagicMock(
            event_type="room",
            start_time=base,
            end_time=base + timedelta(minutes=8),
            zone=None,
        )
        event.room = MagicMock(region_id="13", status=0, pass_area=100,
                               area=120, total_area=None)
        record = prime_entry_to_record(_entry(
            mission_id="M1", timestamp=base + timedelta(minutes=9),
            done_code="ok", timeline=[event],
        ))

        assert record.room_durations_sec == {"13": 480.0}
        assert record.rooms_cleaned == ["13"]


class TestStoredRecordsGetTheirRooms:
    """Every Prime record stored before 4.2.21 has no room data, and the
    sync only appends missions it has not seen. Without filling them in,
    the per-room values would stay empty until each room had been
    cleaned again -- and the overdue rooms would count every room as
    never cleaned."""

    MISSION = "01KXXQM8XZEDJ24701JF121CCH"

    def _history(self):
        from roombapy_prime.models import MissionHistoryEntry

        return [MissionHistoryEntry.from_json({
            "missionId": self.MISSION,
            "timestamp": 1784484000,
            "done": "ok",
            "timeline": {"finEvents": [{
                "type": "room", "ts": 1784483054, "ets": 1784483654,
                "room": {"rid": "11", "status": 0, "passArea": 300, "area": 354},
            }]},
        })]

    def _setup(self, stored):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        store._records.append(stored)
        store.async_save = AsyncMock()
        store.async_backfill_statistics = AsyncMock()
        entry = MagicMock()
        entry.entry_id = "e1"
        entry.title = "Roomba"
        entry.runtime_data.blid = "BLID1"
        entry.runtime_data.mission_store = store
        entry.runtime_data.prime_rest.get_mission_history = AsyncMock(
            return_value=self._history()
        )
        return entry, store

    def _stored(self, **extra):
        return record_of({"id": f"p_{self.MISSION}", "ended_at": "2026-07-19T17:20:00+00:00",
                "started_at": "2026-07-19T17:00:00+00:00", "result": "completed",
                **extra})

    @pytest.mark.asyncio
    async def test_a_record_without_rooms_gets_them_and_is_saved(self):
        from custom_components.roomba_plus import prime_mission_sync as pms

        entry, store = self._setup(self._stored())
        with patch.object(pms, "async_dispatcher_send") as send:
            added = await pms.async_sync_prime_missions(entry)

        assert added == 0, "filling in is not adding a mission"
        assert len(store._records) == 1
        assert store._records[0].rooms_cleaned == ["11"]
        assert store._records[0].room_durations_sec == {"11": 600.0}
        store.async_save.assert_awaited_once()
        send.assert_called_once()
        # And no "finished cleaning" for a mission that ended long ago.
        fired = [c.args[0] for c in pms._hass_of(entry).bus.async_fire.call_args_list]
        assert "roomba_plus_mission_completed" not in fired

    @pytest.mark.asyncio
    async def test_a_record_that_has_rooms_is_left_alone(self):
        from custom_components.roomba_plus import prime_mission_sync as pms

        entry, store = self._setup(self._stored(rooms_cleaned=["99"]))
        with patch.object(pms, "async_dispatcher_send") as send:
            await pms.async_sync_prime_missions(entry)

        assert store._records[0].rooms_cleaned == ["99"]
        store.async_save.assert_not_awaited()
        send.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_filled_record_reaches_the_per_room_history(self):
        """End to end: history entry, stored record, the sensors' read."""
        from custom_components.roomba_plus import prime_mission_sync as pms

        entry, store = self._setup(self._stored())
        with patch.object(pms, "async_dispatcher_send"):
            await pms.async_sync_prime_missions(entry)

        details = store.region_last_cleaned_details()
        assert details["11"]["ended_at"] == datetime.fromtimestamp(
            1784483654, tz=timezone.utc
        ).isoformat()
        assert details["11"]["seconds"] == 600.0
        assert store.room_cleaning_history({"11": "Hall"}) == {
            "Hall": details["11"]["ended_at"]
        }


class TestRoomEstimates:
    """Median over a bounded window, not a running mean."""

    def _store(self, records):
        from unittest.mock import MagicMock

        store = MagicMock()
        store.query = MagicMock(return_value=records_of(records))
        return store

    def _estimate(self, records, room_ids):
        from custom_components.roomba_plus.prime_mission_sync import (
            estimate_room_seconds,
        )

        return estimate_room_seconds(self._store(records), room_ids)

    def test_one_past_mission_is_enough(self):
        """A poor estimate beats no progress indication, which is what
        this replaces."""
        assert self._estimate([{"room_durations_sec": {"13": 600.0}}], ["13"]) == [600.0]

    def test_an_outlier_does_not_move_the_estimate(self):
        """THE reason for a median. One mission where the robot got stuck
        in a doorway for fifty minutes would drag a mean permanently."""
        records = [
            {"room_durations_sec": {"13": 600.0}},
            {"room_durations_sec": {"13": 540.0}},
            {"room_durations_sec": {"13": 3000.0}},
        ]

        assert self._estimate(records, ["13"]) == [600.0]

    def test_a_room_never_cleaned_yields_none(self):
        """set_mission_plan accepts None per room -- Classic has the same
        gap for a newly named room with no cloud estimate yet."""
        assert self._estimate([{"room_durations_sec": {"13": 600.0}}], ["99"]) == [None]

    def test_the_order_matches_the_requested_rooms(self):
        """The list is positional: entry N is the estimate for room N."""
        records = [{"room_durations_sec": {"13": 600.0, "15": 300.0}}]

        assert self._estimate(records, ["15", "13"]) == [300.0, 600.0]

    def test_an_empty_store_yields_all_none(self):
        assert self._estimate([], ["13", "15"]) == [None, None]

    def test_a_failing_store_does_not_raise(self):
        """Estimates are enrichment; cleaning must still start."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.prime_mission_sync import (
            estimate_room_seconds,
        )

        store = MagicMock()
        store.query = MagicMock(side_effect=RuntimeError("corrupt"))

        assert estimate_room_seconds(store, ["13"]) == [None]

    def test_a_total_is_only_given_when_every_room_is_known(self):
        """A partial sum reads as the whole mission and is short by
        however many rooms are missing -- worse than showing nothing,
        because nothing is visibly nothing."""
        from types import SimpleNamespace
        from unittest.mock import patch

        from custom_components.roomba_plus import prime_mission_sync as pms

        data = SimpleNamespace(prime_room_names={"1": "Kitchen"}, mission_store=None)
        with patch.object(pms, "estimate_room_seconds", return_value=[300.0, None]):
            names, total, per_room = pms.prime_mission_plan(data, ["1", "2"])
        # A room without a name keeps its id (#259), one entry per region.
        assert names == ["Kitchen", "2"]
        assert total is None and per_room == [300.0, None]
        with patch.object(pms, "estimate_room_seconds", return_value=[300.0, 200.0]):
            assert pms.prime_mission_plan(data, ["1", "2"])[1] == 500.0


class TestQueryIsCalledWithItsRequiredArgument:
    """`MissionStore.query(days, result=None)` requires `days`.

    Three call sites omitted it. Every one raised TypeError before doing
    any work:

      - the mission sync's duplicate check, so EVERY sync since the
        feature shipped failed at the first line and logged at debug
        level. The store stayed empty and nothing said why.
      - the same sync's statistics update.
      - the diagnostics store summary, which caught the TypeError and
        reported `mission_store: unreadable` -- a store that was fine,
        described as broken.

    A tester's diagnostics download surfaced it (@DaRealGuGu, a15). The
    test suite could not: every test replaces `query` with a MagicMock,
    and a MagicMock accepts any signature. Same shape as the
    `config_entry.hass` bug two hours earlier -- mocks cannot fail a
    contract the real object enforces."""

    def test_the_real_signature_requires_days(self):
        """The premise, asserted rather than assumed. If the library ever
        gives `days` a default, this test says so."""
        import inspect

        from custom_components.roomba_plus.mission_store import MissionStore

        days = inspect.signature(MissionStore.query).parameters["days"]

        assert days.default is inspect.Parameter.empty

    def test_no_production_call_omits_it(self):
        """Broader than the three known sites: any future `query()` with
        no arguments fails the same way."""
        import ast
        import re
        from pathlib import Path

        root = (
            Path(__file__).resolve().parent.parent
            / "custom_components" / "roomba_plus"
        )
        for path in root.glob("*.py"):
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
            # Docstrings too, not just comments: one of them writes
            # "MissionStore.query()'s contract" while describing that
            # contract, and a text search reads the description as the
            # offence. Third time today that a guard flagged its own
            # explanation.
            docstrings = {
                node.body[0].value.value
                for node in ast.walk(tree)
                if isinstance(
                    node,
                    (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef),
                )
                and node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            }
            code = "\n".join(
                line
                for line in source.splitlines()
                if not line.strip().startswith("#")
            )
            for doc in docstrings:
                code = code.replace(doc, "")

            assert not re.search(r"\.query\(\s*\)", code), path.name

    @pytest.mark.asyncio
    async def test_every_stored_record_counts_as_known_however_old(self):
        """Replaces a test that grepped the source for `days=3650`.

        Its concern was right -- a mission missing from the known set is
        re-added on every run -- but it only thought of the DATE side of
        the filter. `store.query()` also skips any record without a
        parseable `started_at`, and that is what re-added @1lyra's
        mission every hour while this test stayed green. Known ids now
        come from every stored record, so neither age nor a missing
        start can hide one.
        """
        from unittest.mock import AsyncMock as _AsyncMock

        from custom_components.roomba_plus import prime_mission_sync as pms
        from custom_components.roomba_plus.mission_store import MissionStore

        alt = datetime(2012, 1, 1, tzinfo=timezone.utc)
        store = MissionStore()
        store._records.append(record_of({"id": "p_old", "started_at": pms._as_iso(alt),
                               "ended_at": pms._as_iso(alt)}))
        store.async_save = _AsyncMock()
        entry = MagicMock()
        entry.runtime_data.mission_store = store
        entry.runtime_data.prime_rest.get_mission_history = _AsyncMock(
            return_value=[_entry(mission_id="old", timestamp=alt, done_code="ok")]
        )

        assert await pms.async_sync_prime_missions(entry) == 0
        assert [r.id for r in store._records] == ["p_old"]


class TestTheFirstSyncRunsWhenItCanSucceed:
    """The sync used to ride the parts coordinator's first refresh, and
    setup awaits that refresh BEFORE assigning `config_entry.runtime_data`.

    So the first attempt reached for runtime data that did not exist,
    raised AttributeError, and a best-effort except filed it at DEBUG.
    The next attempt was that coordinator's own interval -- six hours.

    Net effect: after every restart, clean streak, last mission, last
    duration and area cleaned today read "unknown" for six hours. Which
    is also why they were reported as permanently unknown -- nobody
    watches a sensor for six hours (@utkjmitch).
    """

    def test_the_coordinator_skips_a_run_that_cannot_work(self):
        """Skipping costs nothing: it could never have succeeded."""
        import inspect

        from custom_components.roomba_plus import prime_coordinator

        source = " ".join(inspect.getsource(prime_coordinator).split())
        assert 'getattr( self.config_entry, "runtime_data", None ) is not None' in source

    def test_setup_schedules_the_real_first_sync(self):
        import inspect

        import custom_components.roomba_plus as init_mod

        source = inspect.getsource(init_mod)
        assert "roomba_plus_prime_first_mission_sync" in source

    # That it is scheduled after runtime_data is assigned -- the whole
    # point -- is tested by running the setup: tests/test_prime_setup.py.

    def test_a_failing_sync_does_not_break_setup(self):
        """A robot with no history is a perfectly normal answer, and a
        cloud round trip is not worth failing a setup over."""
        import inspect

        import custom_components.roomba_plus as init_mod

        source = inspect.getsource(init_mod)
        start = source.index("async def _first_mission_sync")
        body = source[start:start + 1200]

        assert "except Exception" in body
        # "async_create_task" without an owner prefix: the task moved from
        # hass to the config entry, so it is cancelled on unload. What
        # this guards is that the sync is scheduled at all.
        assert "async_create_task" in source[start:start + 1600]


class TestTheHistoryIsParsedBeforeItIsConverted:
    """46 missions on the endpoint, 0 imported (@utkjmitch, Y351020).

    `get_mission_history()` returns the **raw** response by design — its
    own docstring calls conversion "a separate, optional step". Nothing
    took that step, so this iterated plain dicts and asked them for
    attributes: `getattr(dict, "mission_id", None)` is None on every
    entry, so every entry converted to None and every one was dropped.

    **Silently, because dropping id-less entries is the correct handling
    of a malformed record.** The data was not malformed; it was
    unparsed.

    The third life of this call site: a wrong `days` argument, then a
    missing `blid`, now a missing parse. Each fix moved the failure one
    layer deeper — and no test covered the path, which is how.
    """

    def test_the_parser_is_called_on_the_response(self):
        import inspect

        from custom_components.roomba_plus import prime_mission_sync

        source = inspect.getsource(prime_mission_sync)

        assert "parse_mission_history(" in source

    def test_raw_dicts_convert_to_nothing(self):
        """The failure mode itself, pinned: this is what the sync saw
        for three releases."""
        from custom_components.roomba_plus.prime_mission_sync import (
            prime_entry_to_record,
        )

        assert prime_entry_to_record({"missionId": "M1", "nMssn": 214}) is None

    def test_a_parsed_entry_converts(self):
        from roombapy_prime.models.mission_history import MissionHistoryEntry

        from custom_components.roomba_plus.prime_mission_sync import (
            prime_entry_to_record,
        )

        entry = MissionHistoryEntry.from_json({
            "missionId": "M1", "nMssn": 214, "durationM": 40, "sqft": 300,
            # A record without a time cannot be placed in the store, so
            # the converter rejects it -- correctly, and separately from
            # the parse failure this class is about.
            "timestamp": 1786000000, "startTime": 1786000000,
        })

        assert prime_entry_to_record(entry) is not None

    def test_the_tracker_blind_spot_is_documented(self):
        """`record_success` fires after the fetch, which did succeed. The
        loss happens past the exception boundary, in data nothing
        watches — so `never_succeeded` stayed empty while 46 missions
        evaporated."""
        import inspect

        from custom_components.roomba_plus import prime_mission_sync

        source = inspect.getsource(prime_mission_sync)

        assert "past the exception" in source


class TestTheMissionErrorComesFromTheTimeline:
    """@utkjmitch's 49-mission archive on a Y351020: `error_code` was
    `None` on **all 49 records**, on a robot with 16 missions ending
    `stuck`.

    The timelines were not empty — 111 error events across them, and
    **93 of those were error 48**, the blocked-entrance code. One number
    that describes that household completely.

    So a mission that plainly failed reported no error at mission level,
    and the record said nothing was wrong.
    """

    def _entry(self, mission_error, timeline_errors):
        from types import SimpleNamespace

        return SimpleNamespace(
            error_code=mission_error,
            timeline=[
                SimpleNamespace(error=SimpleNamespace(value=code))
                for code in timeline_errors
            ],
        )

    def _first(self, entry):
        from custom_components.roomba_plus.prime_mission_sync import (
            _first_timeline_error,
        )

        return _first_timeline_error(entry)

    def test_the_timeline_supplies_what_the_mission_did_not(self):
        assert self._first(self._entry(None, [48, 48])) == 48

    def test_the_first_error_wins(self):
        """The error that ended a mission is the one worth recording. A
        robot that recovers from one obstacle and fails on another is
        rarer than one that stops at the first."""
        assert self._first(self._entry(None, [48, 15])) == 48

    def test_a_clean_timeline_yields_nothing(self):
        from types import SimpleNamespace

        assert self._first(SimpleNamespace(timeline=[])) is None
        assert self._first(SimpleNamespace(timeline=None)) is None

    def test_an_unreadable_timeline_does_not_raise(self):
        """Leaving the field as it was is what it would have been
        anyway."""
        from types import SimpleNamespace

        entry = SimpleNamespace(timeline=[SimpleNamespace(error=None)])

        assert self._first(entry) is None

    def test_a_mission_level_code_is_not_overwritten(self):
        """The fallback only fires when the mission itself said
        nothing."""
        import inspect

        from custom_components.roomba_plus import prime_mission_sync

        source = inspect.getsource(prime_mission_sync)

        assert 'if target == "error_code" and value is None:' in source


class TestTheDoneCodeTableMatchesTheRealEnum:
    """@chairstacker (#68, #69): `clean_streak` and `area_cleaned_today`
    both read 0 on a robot with 128 stored missions.

    The table mapped eight invented keys — `success`, `completed`,
    `failed`, `aborted` and so on. `DoneCode` in roombapy-prime carries
    nineteen entirely different ones, and the confirmed real value is
    `ok`, from his own mission history.

    So every mission he ever ran mapped to "unknown", which no sensor
    counts.
    """

    def test_the_confirmed_value_maps_to_completed(self):
        from custom_components.roomba_plus.prime_mission_sync import (
            _DONE_CODE_TO_RESULT,
        )

        assert _DONE_CODE_TO_RESULT["ok"] == "completed"

    def test_every_key_exists_in_the_library_enum(self):
        """A key the robot cannot send is dead weight, and its presence
        suggests coverage that is not there."""
        from roombapy_prime.models.mission_history import DoneCode

        from custom_components.roomba_plus.prime_mission_sync import (
            _DONE_CODE_TO_RESULT,
        )

        # `inc` is on the wire (@jdapaetz2's 405 Combo, 6 of 32 runs)
        # but not in the enum, which guessed `incomplete`; the library
        # hands it over as the raw string.
        real = {str(member.value) for member in DoneCode} | {"inc"}
        invented = sorted(set(_DONE_CODE_TO_RESULT) - real)

        assert not invented, (
            f"{invented} are not DoneCode values -- a robot cannot send "
            f"them, so mapping them covers nothing"
        )

    def test_most_of_the_enum_is_covered(self):
        """Not all of it: an unmatched code still becomes 'unknown'
        rather than being guessed into a bucket. But a table covering
        two of nineteen is the bug this class exists for."""
        from roombapy_prime.models.mission_history import DoneCode

        from custom_components.roomba_plus.prime_mission_sync import (
            _DONE_CODE_TO_RESULT,
        )

        # THE ELEVEN CONFIRMED ONES, not all nineteen. Eight members
        # of DoneCode appear nowhere in app 3.0.0 -- not as written,
        # not as the abbreviations the confirmed values predict. They
        # are placeholders, and mapping them would claim coverage that
        # does not exist.
        confirmed = {
            "ok", "busy", "dndEnd", "returnHomeEnd", "timeboxEnd",
            "cncl", "usrSlp", "plcDoc", "usrEnd", "usrSpt", "batcncl",
        }
        assert confirmed <= set(_DONE_CODE_TO_RESULT), (
            f"missing: {sorted(confirmed - set(_DONE_CODE_TO_RESULT))}"
        )
        assert set(_DONE_CODE_TO_RESULT) <= {str(m.value) for m in DoneCode} | {"inc"}


class TestStuckAndIncompleteRuns:
    """@jdapaetz2 (405 Combo): of 32 runs, 14 ended `stuck` and 6 `inc`,
    and all 20 were filed "unknown". The newest ended `inc`, so the
    day's area, the streak and the last result stayed empty."""

    def _result(self, done):
        from custom_components.roomba_plus.prime_mission_sync import (
            prime_entry_to_record,
        )

        record = prime_entry_to_record(_entry(
            mission_id="a", timestamp=datetime(2026, 11, 18, tzinfo=timezone.utc),
            done_code=done,
        ))
        assert record is not None
        return record.result

    def test_stuck_is_stuck(self):
        from roombapy_prime.models.mission_history import DoneCode

        assert self._result("stuck") == "stuck"
        # As the library parses it, an enum member.
        assert self._result(DoneCode.STUCK) == "stuck"

    def test_inc_is_cancelled(self):
        assert self._result("inc") == "cancelled"

    def test_an_unmatched_code_is_still_unknown(self):
        assert self._result("somethingNew") == "unknown"


class TestSensorsRefreshAfterSync:
    """@chairstacker: clean_streak and area_cleaned_today were correct
    only after a reload, never when the mission ended.

    The sync writes the store; the mission sensors read it live and
    listen for EVENT_MISSION_COMPLETED to know when to re-read. The
    MQTT path fires it. The Prime cloud sync wrote the same store and
    never fired it, so the value sat stale until something else rebuilt
    the entities.
    """

    @pytest.mark.asyncio
    async def test_the_sync_fires_mission_completed(self):
        import inspect

        from custom_components.roomba_plus import prime_mission_sync
        from custom_components.roomba_plus.const import EVENT_MISSION_COMPLETED

        source = inspect.getsource(prime_mission_sync)

        assert "EVENT_MISSION_COMPLETED" in source
        assert "async_fire" in source
        # The same event the MQTT path uses, not a parallel signal.
        assert EVENT_MISSION_COMPLETED == "roomba_plus_mission_completed"

    @pytest.mark.asyncio
    async def test_it_carries_the_entry_id(self):
        """One household can hold several robots; a mission on one must
        not refresh another's counters."""
        import inspect

        from custom_components.roomba_plus import prime_mission_sync

        source = inspect.getsource(prime_mission_sync)

        assert '"entry_id": config_entry.entry_id' in source


class TestALegacyRecordIsNotReAddedEveryHour:
    """@1lyra: "finished cleaning" in the Activity log every hour, robot idle.

        MissionStore: duplicate record p_01M2B4… dropped (MQTT re-delivery)
        roomba_plus: added 1 mission record(s) from Prime history

    A Prime record written before `started_at` fell back to the end time
    has no `started_at`. `store.query()` skips such records, so the sync's
    `known` set never contained its id and every poll rebuilt it as new.
    `async_append` then recognised the duplicate and dropped it -- but
    returned nothing, so the sync counted it as added anyway, saved,
    backfilled statistics and fired EVENT_MISSION_COMPLETED.

    WHY NO TEST CAUGHT IT. Every reconciliation test replaced
    `store.query` with a mock returning ready-made ids -- exactly the
    filter that caused this never ran. These use a real MissionStore.
    """

    MISSION = "01M2B4YPD1CQ7ZMVMM2MMV3FCJ"
    ENDED = datetime(2026, 9, 20, 9, 30, tzinfo=timezone.utc)

    def _setup(self, legacy_record):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        store._records.append(legacy_record)
        store.async_save = AsyncMock()
        store.async_backfill_statistics = AsyncMock()

        entry = MagicMock()
        entry.entry_id = "e1"
        entry.title = "Roomba"
        entry.runtime_data.mission_store = store
        entry.runtime_data.prime_rest.get_mission_history = AsyncMock(
            return_value=[_entry(mission_id=self.MISSION, timestamp=self.ENDED,
                                 done_code="ok")]
        )
        bus = MagicMock()
        entry.runtime_data.hass_ref.bus = bus
        return entry, store, bus

    def _legacy(self):
        """Shaped as the store holds it: id and end, no start."""
        from custom_components.roomba_plus.prime_mission_sync import _as_iso

        return record_of({"id": f"p_{self.MISSION}", "ended_at": _as_iso(self.ENDED),
                "result": "completed"})

    @pytest.mark.asyncio
    async def test_a_stored_legacy_record_is_recognised_as_known(self):
        from custom_components.roomba_plus import prime_mission_sync as pms

        entry, store, bus = self._setup(self._legacy())

        added = await pms.async_sync_prime_missions(entry)

        assert added == 0, "an already-stored mission is not a new one"
        assert len(store._records) == 1, "and it must not be stored twice"
        bus.async_fire.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_legacy_record_beyond_the_duplicate_window_is_not_copied(self):
        """The worse variant. `async_append` only compares against the
        last five records; a legacy record further back was not dropped
        but APPENDED a second time, and the mission counted twice."""
        from custom_components.roomba_plus import prime_mission_sync as pms

        entry, store, _bus = self._setup(self._legacy())
        for i in range(6):   # push the legacy record out of the 5-record window
            store._records.append(record_of({"id": f"p_other_{i}",
                                   "started_at": "2026-09-21T08:00:00+00:00",
                                   "ended_at": f"2026-09-21T0{i}:30:00+00:00"}))

        await pms.async_sync_prime_missions(entry)

        ids = [r.id for r in store._records]
        assert ids.count(f"p_{self.MISSION}") == 1


class TestOnlyStoredRecordsCount:
    """The second layer of the @1lyra fix, tested on its own.

    With the known-id fix in place the sync no longer reaches a dropped
    duplicate, so nothing above would notice if the counting went back to
    ignoring what `async_append` reports. These pin that contract."""

    @pytest.mark.asyncio
    async def test_async_append_reports_a_dropped_duplicate(self):
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        rec = record_of({"id": "p_x", "started_at": "2026-09-20T09:00:00+00:00",
               "ended_at": "2026-09-20T09:30:00+00:00"})

        assert await store.async_append(replace(rec)) is True
        assert await store.async_append(replace(rec)) is False
        assert len(store._records) == 1

    @pytest.mark.asyncio
    async def test_a_dropped_record_is_neither_counted_nor_announced(self):
        """Whatever the reason a record is dropped, the sync must not
        save, backfill or fire EVENT_MISSION_COMPLETED for it."""
        from unittest.mock import AsyncMock as _AsyncMock

        from custom_components.roomba_plus import prime_mission_sync as pms

        store = MagicMock()
        store.records = records_of([])
        store.async_append = _AsyncMock(return_value=False)
        store.async_save = _AsyncMock()
        entry = MagicMock()
        entry.runtime_data.mission_store = store
        entry.runtime_data.prime_rest.get_mission_history = _AsyncMock(
            return_value=[_entry(mission_id="z",
                                 timestamp=datetime(2026, 9, 20, tzinfo=timezone.utc),
                                 done_code="ok")]
        )
        bus = MagicMock()
        entry.runtime_data.hass_ref.bus = bus

        assert await pms.async_sync_prime_missions(entry) == 0
        store.async_save.assert_not_awaited()
        bus.async_fire.assert_not_called()


#: The keys of the Classic `roomba_plus_mission_completed` payload, which
#: test_callbacks.py pins for Classic. One schema on both generations.
MISSION_COMPLETED_KEYS = {
    "entry_id", "name", "rooms_cleaned", "area_sqft", "stuck_count",
    "result", "ended_by", "is_anomalous", "anomaly_reason", "recommended_action",
    "robot_lifted", "mission_id", "missions_added",
}


class TestPrimeMissionCompletedHasTheClassicShape:
    """I5 of the card plan: Prime sent `entry_id` alone, Classic a full
    payload. The logbook, automations and the mission-completed event
    entity now read one shape."""

    @pytest.mark.asyncio
    async def test_the_payload_describes_the_newest_mission(self):
        from custom_components.roomba_plus import prime_mission_sync as pms
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        store.async_save = AsyncMock()
        store.async_backfill_statistics = AsyncMock()
        entry = MagicMock()
        entry.entry_id = "e1"
        entry.title = "Combo"
        entry.runtime_data.mission_store = store
        entry.runtime_data.prime_rest.get_mission_history = AsyncMock(
            return_value=[
                _entry(mission_id="old", done_code="ok",
                       timestamp=datetime(2026, 9, 19, 9, tzinfo=timezone.utc)),
                _entry(mission_id="new", done_code="ok", square_feet_covered=310,
                       timestamp=datetime(2026, 9, 20, 9, tzinfo=timezone.utc)),
            ]
        )
        # The backfill the sync schedules goes onto the entry (4.5.0);
        # close_entry_tasks closes it. A bare MagicMock leaves it
        # unawaited, and pytest then reports it against whichever test
        # happens to be running.
        from tests.conftest import close_entry_tasks, hass_mock

        close_entry_tasks(entry)
        entry.runtime_data.hass_ref = hass_mock()
        bus = entry.runtime_data.hass_ref.bus

        with patch.object(pms, "_async_update_profile", AsyncMock()):
            assert await pms.async_sync_prime_missions(entry) == 2

        bus.async_fire.assert_called_once()
        name, payload = bus.async_fire.call_args.args
        assert name == "roomba_plus_mission_completed"
        assert set(payload) == MISSION_COMPLETED_KEYS
        assert payload["entry_id"] == "e1"
        assert payload["name"] == "Combo"
        assert payload["mission_id"] == "p_new"
        assert payload["area_sqft"] == 310
        assert payload["missions_added"] == 2
        assert payload["stuck_count"] is None


class TestPresenceSensorsFromPrimeRecords:
    """4.6.0: the presence sensors read the gaps between stored missions,
    which Prime records carry as well as Classic ones."""

    def test_values_from_prime_records(self):
        from datetime import timedelta
        from unittest.mock import MagicMock

        from homeassistant.util import dt as dt_util

        from custom_components.roomba_plus.mission_store import MissionStore
        from custom_components.roomba_plus.sensor_core import SENSORS, RoombaSensor

        now = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        store = MissionStore()
        store._records = [
            record_of({
                "id": f"p_{i}", "result": "completed", "duration_min": 30,
                "started_at": (now - timedelta(days=4 - i, hours=1)).isoformat(),
                "ended_at": (now - timedelta(days=4 - i, minutes=30)).isoformat(),
            })
            for i in range(4)
        ]
        entry = MagicMock()
        entry.runtime_data.mission_store = store
        values = {}
        for description in SENSORS:
            if description.key in (
                "presence_clean_opportunities_7d",
                "presence_clean_utilisation_7d",
                "next_likely_clean_window",
            ):
                sensor = RoombaSensor(None, "BLID", description, entry)
                values[description.key] = sensor.native_value
        assert values["presence_clean_opportunities_7d"] == 3
        assert values["presence_clean_utilisation_7d"] == 100.0
        assert values["next_likely_clean_window"] is not None


class TestTheCommandOfAPrimeMission:
    """4.6.0: the history's `cmd` is a MissionCommandRecord. Its initiator
    is the word, its regions the rooms asked for (A5)."""

    @staticmethod
    def _record(cmd):
        from roombapy_prime.models.mission_history import MissionCommandRecord

        from custom_components.roomba_plus.prime_mission_sync import prime_entry_to_record

        return prime_entry_to_record(_entry(
            mission_id="m1", timestamp=datetime(2026, 7, 28, tzinfo=timezone.utc),
            command=MissionCommandRecord.from_json(cmd),
        ))

    def test_the_initiator_is_the_word_not_the_record(self):
        record = self._record({
            "command": "start", "initiator": "rmtApp", "robot_id": "0123456789ABCDEF",
        })
        assert record.initiator == "rmtApp"
        assert "0123456789ABCDEF" not in str(record)

    def test_rooms_asked_for(self):
        record = self._record({
            "command": "start", "initiator": "rmtApp", "p2map_id": "M1",
            "regions": [{"region_id": "10", "type": "rid"}, {"region_id": "11", "type": "rid"}],
        })
        assert record.requested_region_ids == ["10", "11"]
        assert record.scope == "rooms"

    def test_the_cleaning_mode_of_the_start(self):
        """B14 (4.6.0): in the Classic `cmd` shape, from the start's params
        or else a region's."""
        top = self._record({"command": "start", "params": {"operatingMode": 4}})
        assert top.command == {"operatingMode": 4}
        region = self._record({"command": "start", "regions": [
            {"region_id": "10", "type": "rid"},
            {"region_id": "11", "type": "rid", "params": {"operatingMode": 32}},
        ]})
        assert region.command == {"operatingMode": 32}
        assert self._record({"command": "start"}).command is None

    def test_a_whole_home_start(self):
        record = self._record({"command": "start", "initiator": "schedule"})
        assert record.scope == "whole_home"
        assert record.requested_region_ids is None


class TestTheSyncTakesTheEndFigures:
    """B12, B11 (4.6.0): a new record gets the battery figures and the
    estimate the coordinator kept for its mission number."""

    @pytest.mark.asyncio
    async def test_the_figures_go_on_the_record(self):
        from custom_components.roomba_plus import prime_mission_sync as sync

        cases = TestReconciliation()
        entry, store = cases._config_entry([cases._hist("a", 27)])
        seen = []
        with patch.object(sync.mission_battery, "take_prime", side_effect=lambda d, r: seen.append(r.id)):
            await sync.async_sync_prime_missions(entry)
        assert seen == ["p_a"]


class TestTheArchiveFollowsTheSync:
    """4.6.0, A4: every record the history gives goes to the archive."""

    @pytest.mark.asyncio
    async def test_records_reach_the_archive(self):
        from custom_components.roomba_plus.prime_mission_archive import PrimeMissionArchive
        from custom_components.roomba_plus.prime_mission_sync import async_sync_prime_missions

        cases = TestReconciliation()
        entry, store = cases._config_entry([cases._hist("a", 27), cases._hist("b", 28)], existing=["p_a"])
        store.add_missing_room_data = MagicMock(return_value=False)
        store.add_missing_command_data = MagicMock(return_value=False)
        store.async_save = AsyncMock()
        archive = PrimeMissionArchive()
        archive.async_save = AsyncMock()
        entry.runtime_data.prime_mission_archive = archive
        await async_sync_prime_missions(entry)
        assert [r.id for r in archive.records] == ["p_a", "p_b"]
        archive.async_save.assert_awaited_once()


class TestWhatARepeatNeeds:
    """4.8-10: which requested ids were zones, and the map."""

    def test_zones_and_the_map_are_kept(self):
        record = TestTheCommandOfAPrimeMission._record({
            "command": "start", "initiator": "rmtApp", "p2map_id": "M1",
            "regions": [{"region_id": "10", "type": "rid"}, {"region_id": "3", "type": "zid"}],
        })
        assert record.requested_region_ids == ["10", "3"]
        assert record.requested_zone_ids == ["3"]
        assert record.requested_map_id == "M1"

    def test_rooms_only_have_no_zone_list(self):
        record = TestTheCommandOfAPrimeMission._record({
            "command": "start", "regions": [{"region_id": "10", "type": "rid"}],
        })
        assert record.requested_zone_ids is None


class TestAMissionThatDidNotRunCleanedNothing:
    """@tmendo's Roomba Mini (#286): a mission in which the robot did not
    run (`runM` 0), such as emptying the bin from the app, repeats the
    area of the mission before it (279 sqft for mission 160 after 279 for
    159, 699 after 699 for 124). The Combo and the 416 report 0 there.
    The area went into the store twice, and into area cleaned today and
    the long-term statistics with it."""

    @staticmethod
    def _record(**fields):
        from roombapy_prime.models import MissionHistoryEntry

        from custom_components.roomba_plus.prime_mission_sync import (
            prime_entry_to_record,
        )

        return prime_entry_to_record(MissionHistoryEntry.from_json({
            "missionId": "M1", "timestamp": 1796654198, "startTime": 1796653228,
            "done": "ok", **fields,
        }))

    def test_the_repeated_area_is_not_counted(self):
        """Mission 160 from the recording, an evac from the app."""
        record = self._record(cmd={"command": "evac", "initiator": "rmtApp"},
                              sqft=279, durationM=0, runM=0)
        assert record.area_sqft == 0

    @pytest.mark.parametrize(("run", "sqft"), [(1, 32), (None, 279)])
    def test_a_mission_that_ran_or_says_nothing_keeps_its_area(self, run, sqft):
        fields = {"sqft": sqft, "durationM": 3}
        if run is not None:
            fields["runM"] = run
        assert self._record(**fields).area_sqft == sqft


class TestABinEmptiedFromTheAppIsNoMission:
    """@tmendo's Mini (#286): emptying the bin from the app is a mission
    of its own in the history, `evac`, no running time, done "ok"."""

    _record = staticmethod(TestAMissionThatDidNotRunCleanedNothing._record)

    def test_it_is_evac_only(self):
        record = self._record(cmd={"command": "evac", "initiator": "rmtApp"},
                              sqft=279, durationM=0, runM=0)
        assert record.result == "evac_only"

    @pytest.mark.parametrize(("command", "run"), [("start", 0), ("evac", 3)])
    def test_a_start_or_a_run_stays_a_mission(self, command, run):
        """A start that never ran is a cancelled or failed mission, not a
        bin run; and an evac that ran is something this has not seen."""
        record = self._record(cmd={"command": command, "initiator": "rmtApp"},
                              sqft=0, durationM=0, runM=run)
        assert record.result == "completed"

    @pytest.mark.asyncio
    async def test_one_stored_before_leaves_the_store(self):
        """Stored as "completed" before: the next sync takes it out, the
        archive keeps it, and the missions around it stay."""
        from roombapy_prime.models import MissionHistoryEntry

        from custom_components.roomba_plus.mission_store import MissionStore
        from custom_components.roomba_plus.prime_mission_archive import PrimeMissionArchive
        from custom_components.roomba_plus.prime_mission_sync import (
            async_sync_prime_missions,
            prime_entry_to_record,
        )

        def entry(n, command, run):
            return MissionHistoryEntry.from_json({
                "missionId": f"M{n}", "nMssn": n, "timestamp": 1796654198 + n * 3600,
                "startTime": 1796653228 + n * 3600, "done": "ok", "runM": run,
                "durationM": run, "sqft": 279, "cmd": {"command": command,
                                                       "initiator": "rmtApp"},
            })

        history = [entry(159, "start", 32), entry(160, "evac", 0), entry(161, "start", 60)]
        store = MissionStore()
        for e in history:
            old = prime_entry_to_record(e)
            old.result = "completed"   # as 4.8 stored it
            store.append_validated(old)
        archive = PrimeMissionArchive()
        config_entry = MagicMock()
        config_entry.runtime_data.prime_rest.get_mission_history = AsyncMock(return_value=history)
        config_entry.runtime_data.mission_store = store
        config_entry.runtime_data.prime_mission_archive = archive
        store.async_save = AsyncMock()
        archive.async_save = AsyncMock()

        assert await async_sync_prime_missions(config_entry) == 0
        assert [r.number for r in store.records] == [159, 161]
        store.async_save.assert_awaited()
        assert {r.number: r.result for r in archive.records}[160] == "evac_only"
