"""The obstacle image review of a Classic robot's last mission (#271)."""

from __future__ import annotations

from tests.clients import classic_client
from tests.config_entries import make_entry
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed
from roombapy_prime import CloudError, CloudErrorReason
from roombapy_prime.models import MissionImageReview

from custom_components.roomba_plus import obstacle_review as orv
from custom_components.roomba_plus.const import EVENT_MISSION_COMPLETED
from tests.clients import cloud_client
from tests.mission_records import record_of

#: The shape of @Jamd-PT's answer for a j9+ mission (30 Nov 2026),
#: placeholders only: one image, a phone holding its key, two file types
#: the app's own sample lacks.
FIELD_ANSWER: dict[str, Any] = {
    "approval_status": "unapproved",
    "creation_time": 1_000_000,
    "manifest": {
        "error": "SUCCESS",
        "schema_version": 1,
        "files": [
            {"name": "edek_list", "type": "edek_list"},
            {"name": "kek", "type": "edek_list_kek",
             "edek_list_kek": {"association_id": "ANDROID-OTHER-PHONE"}},
            {"name": "img", "type": "image", "image": {
                "class_label": "shoes", "confidence": 0.838, "event_type": "ODOA_KOZ",
                "region_id": "12", "taxonomy_name": "irobot_objects_odoa_v3"}},
            {"name": "mission", "type": "mission"},
            {"name": "telemetry", "type": "telemetry"},
        ],
    },
}
CREATED = dt_util.utc_from_timestamp(1_000_000)


def _review(answer: dict[str, Any] | None = FIELD_ANSWER) -> MissionImageReview:
    if answer is None:
        return MissionImageReview.no_images(685)
    return MissionImageReview.from_json(answer, 685)


class TestWhichRobotsAreOffered:
    @pytest.mark.parametrize("sku", ["c975840", "j755020", "J955020", "x015020", "q700020"])
    def test_the_apps_camera_skus(self, sku: str) -> None:
        assert orv.offers_obstacle_review(sku)

    @pytest.mark.parametrize("sku", ["R980020", "i755020", "s955020", "m613820", "V185020", "", None, 7])
    def test_robots_without_the_review(self, sku: Any) -> None:
        assert not orv.offers_obstacle_review(sku)


class TestTheSummaryHoldsCountsOnly:
    def test_a_field_answer(self) -> None:
        summary = orv.summarize(_review(), 685, CREATED + timedelta(days=1))

        assert summary == {
            "mission_number": 685,
            "status": "ready_for_review",
            "image_count": 1,
            "categories": {"shoes": 1},
            "expires_at": (CREATED + timedelta(days=7)).isoformat(),
            "checked_at": (CREATED + timedelta(days=1)).isoformat(timespec="seconds"),
        }
        text = repr(summary)
        for private in ("ANDROID", "12", "0.838", "ODOA_KOZ", "img"):
            assert private not in text.replace("685", "")

    def test_no_images(self) -> None:
        summary = orv.summarize(_review(None), 685, CREATED)

        assert (summary["status"], summary["image_count"], summary["categories"]) == (
            "no_images", 0, {},
        )

    def test_an_open_review_reads_expired_after_seven_days(self) -> None:
        summary = orv.summarize(_review(), 685, CREATED)

        assert orv.shown_status(summary, CREATED + timedelta(days=6)) == "ready_for_review"
        assert orv.shown_status(summary, CREATED + timedelta(days=7)) == "time_expired"
        assert orv.shown_status({**summary, "status": "completed"}, CREATED + timedelta(days=9)) == "completed"
        assert orv.shown_status(None, CREATED) is None


def _entry(hass: Any, *, api: Any, n_mssn: Any = 685, entry_id: str = "e1") -> MagicMock:
    entry = make_entry()
    entry.entry_id = entry_id
    entry.options = {"obstacle_review": True}
    entry.runtime_data.blid = "0123456789ABCDEF"
    entry.runtime_data.roomba = classic_client()
    entry.runtime_data.mission_store = MagicMock()
    entry.runtime_data.mission_store.find_by_id.side_effect = (
        lambda mission_id: record_of({"id": mission_id, "nMssn": n_mssn}) if mission_id == "m1" else None
    )
    entry.runtime_data.cloud_coordinator = MagicMock()
    entry.runtime_data.cloud_coordinator.api = api
    entry.async_create_task.side_effect = lambda h, coro, name=None: h.async_create_task(coro)
    return entry


async def _mission_ends(hass: Any, entry_id: str = "e1") -> None:
    hass.bus.async_fire(EVENT_MISSION_COMPLETED, {"entry_id": entry_id, "mission_id": "m1"})
    await hass.async_block_till_done()


async def _minutes_later(hass: Any, minutes: float) -> None:
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=minutes))
    await hass.async_block_till_done()


class TestTheReviewIsFetchedAfterTheMission:
    @pytest.mark.asyncio
    async def test_fetched_at_two_and_fifteen_minutes_until_images_come(self, hass: Any) -> None:
        api = cloud_client(get_mission_image_review=AsyncMock(side_effect=[_review(None), _review()]))
        checker = orv.ObstacleReviewChecker(hass, _entry(hass, api=api))
        seen: list[int] = []
        checker.add_listener(lambda: seen.append(1))
        checker.start()

        await _mission_ends(hass)
        await _minutes_later(hass, 1)
        assert api.get_mission_image_review.await_count == 0
        await _minutes_later(hass, 3)
        assert checker.latest is not None and checker.latest["status"] == "no_images"
        await _minutes_later(hass, 16)
        await _minutes_later(hass, 61)

        assert [c.args for c in api.get_mission_image_review.await_args_list] == [
            ("0123456789ABCDEF", 685), ("0123456789ABCDEF", 685),
        ]
        assert checker.latest["image_count"] == 1
        assert len(seen) == 2
        assert checker.diagnostics()["checks_pending"] == 0
        checker.stop()

    @pytest.mark.asyncio
    async def test_without_images_all_three_attempts_run(self, hass: Any) -> None:
        api = cloud_client(get_mission_image_review=AsyncMock(return_value=_review(None)))
        checker = orv.ObstacleReviewChecker(hass, _entry(hass, api=api))
        checker.start()

        await _mission_ends(hass)
        for minutes in (3, 16, 61):
            await _minutes_later(hass, minutes)

        assert api.get_mission_image_review.await_count == 3
        checker.stop()

    @pytest.mark.asyncio
    async def test_a_cloud_failure_keeps_the_last_result_and_raises_nothing(self, hass: Any) -> None:
        api = cloud_client(get_mission_image_review=AsyncMock(
            side_effect=CloudError("down", reason=CloudErrorReason.CONNECTION_FAILED)
        ))
        checker = orv.ObstacleReviewChecker(hass, _entry(hass, api=api))
        checker.latest = {"status": "completed"}
        checker.start()

        await _mission_ends(hass)
        await _minutes_later(hass, 3)

        assert checker.latest == {"status": "completed"}
        assert checker.last_error == "RoombaError"
        checker.stop()

    @pytest.mark.asyncio
    async def test_another_robots_mission_is_not_this_ones(self, hass: Any) -> None:
        api = cloud_client(get_mission_image_review=AsyncMock(return_value=_review()))
        checker = orv.ObstacleReviewChecker(hass, _entry(hass, api=api))
        checker.start()

        await _mission_ends(hass, entry_id="other")
        await _minutes_later(hass, 3)

        api.get_mission_image_review.assert_not_awaited()
        checker.stop()

    @pytest.mark.asyncio
    async def test_a_mission_without_a_number_is_not_asked_for(self, hass: Any) -> None:
        api = cloud_client(get_mission_image_review=AsyncMock(return_value=_review()))
        checker = orv.ObstacleReviewChecker(hass, _entry(hass, api=api, n_mssn=None))
        checker.start()

        await _mission_ends(hass)
        await _minutes_later(hass, 3)

        api.get_mission_image_review.assert_not_awaited()
        checker.stop()

    @pytest.mark.asyncio
    async def test_the_robots_number_before_the_cloud_history_has_it(self, hass: Any) -> None:
        """@Jamd-PT, #271, b15: the record built at the mission's end has no
        `nMssn` yet -- the cloud history brings it later -- so the review
        of mission 693 was never asked for. The robot still reports the
        finished mission's number."""
        api = cloud_client(get_mission_image_review=AsyncMock(return_value=_review(None)))
        entry = _entry(hass, api=api, n_mssn=None)
        entry.runtime_data.roomba.master_state = {
            "state": {"reported": {"cleanMissionStatus": {"nMssn": 693, "phase": "charge"}}}
        }
        checker = orv.ObstacleReviewChecker(hass, entry)
        checker.start()

        await _mission_ends(hass)
        await _minutes_later(hass, 3)

        api.get_mission_image_review.assert_awaited_once_with("0123456789ABCDEF", 693)
        assert checker.latest is not None and checker.latest["status"] == "no_images"
        checker.stop()

    @pytest.mark.asyncio
    async def test_the_records_number_comes_first(self, hass: Any) -> None:
        api = cloud_client(get_mission_image_review=AsyncMock(return_value=_review(None)))
        entry = _entry(hass, api=api, n_mssn=685)
        entry.runtime_data.roomba.master_state = {
            "state": {"reported": {"cleanMissionStatus": {"nMssn": 686}}}
        }
        checker = orv.ObstacleReviewChecker(hass, entry)
        checker.start()

        await _mission_ends(hass)
        await _minutes_later(hass, 3)

        api.get_mission_image_review.assert_awaited_once_with("0123456789ABCDEF", 685)
        checker.stop()

    @pytest.mark.asyncio
    async def test_stop_cancels_what_is_pending(self, hass: Any) -> None:
        api = cloud_client(get_mission_image_review=AsyncMock(return_value=_review()))
        checker = orv.ObstacleReviewChecker(hass, _entry(hass, api=api))
        checker.start()
        await _mission_ends(hass)

        checker.stop()
        await _minutes_later(hass, 61)

        api.get_mission_image_review.assert_not_awaited()


class TestTheSensor:
    def _sensor(self, hass: Any, latest: dict[str, Any] | None) -> orv.RoombaObstacleReviewSensor:
        checker = orv.ObstacleReviewChecker(hass, _entry(hass, api=cloud_client()))
        checker.latest = latest
        return orv.RoombaObstacleReviewSensor(None, "0123456789ABCDEF", checker._entry, checker)

    def test_state_and_attributes(self, hass: Any) -> None:
        summary = orv.summarize(_review(), 685, CREATED)
        summary["expires_at"] = (dt_util.utcnow() + timedelta(days=3)).isoformat()
        sensor = self._sensor(hass, summary)

        assert sensor.native_value == "ready_for_review"
        assert sensor.extra_state_attributes["categories"] == {"shoes": 1}
        assert sensor.extra_state_attributes["image_count"] == 1
        assert sensor.options == orv.STATES
        assert sensor.unique_id.endswith("_obstacle_review")

    def test_nothing_fetched_yet(self, hass: Any) -> None:
        assert self._sensor(hass, None).native_value is None

    def test_an_open_review_past_its_time(self, hass: Any) -> None:
        summary = orv.summarize(_review(), 685, CREATED)
        assert self._sensor(hass, summary).native_value == "time_expired"


class TestTheSensorAcrossARestart:
    @pytest.mark.asyncio
    async def test_the_last_review_is_kept_and_expires_on_time(self, hass: Any) -> None:
        from homeassistant.core import State
        from pytest_homeassistant_custom_component.common import mock_restore_cache

        expires = dt_util.utcnow() + timedelta(hours=1)
        mock_restore_cache(hass, [State("sensor.robot_obstacle_review", "ready_for_review", {
            "mission_number": 685, "image_count": 1, "categories": {"shoes": 1},
            "expires_at": expires.isoformat(), "checked_at": CREATED.isoformat(),
        })])
        checker = orv.ObstacleReviewChecker(hass, _entry(hass, api=cloud_client()))
        sensor = orv.RoombaObstacleReviewSensor(None, "0123456789ABCDEF", checker._entry, checker)
        sensor.hass = hass
        sensor.entity_id = "sensor.robot_obstacle_review"
        sensor.async_write_ha_state = MagicMock()
        sensor._async_write_ha_state = MagicMock()

        await sensor.async_added_to_hass()
        assert sensor.native_value == "ready_for_review"
        assert sensor.extra_state_attributes["mission_number"] == 685

        async_fire_time_changed(hass, expires + timedelta(seconds=1))
        await hass.async_block_till_done()
        sensor.async_write_ha_state.assert_called()
        assert orv.shown_status(sensor._summary, expires + timedelta(seconds=1)) == "time_expired"

        # A new review replaces the kept one at once.
        checker.latest = {"status": "no_images", "mission_number": 686}
        checker._listeners[0]()
        assert sensor.native_value == "no_images"


class TestWhatTheCheckerLeavesAlone:
    @pytest.mark.asyncio
    async def test_a_mission_number_that_is_not_a_number(self, hass: Any) -> None:
        api = cloud_client(get_mission_image_review=AsyncMock(return_value=_review()))
        checker = orv.ObstacleReviewChecker(hass, _entry(hass, api=api, n_mssn="abc"))
        checker.start()

        await _mission_ends(hass)
        await _minutes_later(hass, 3)

        api.get_mission_image_review.assert_not_awaited()
        checker.stop()

    @pytest.mark.asyncio
    async def test_without_a_cloud_connection_nothing_is_asked(self, hass: Any) -> None:
        entry = _entry(hass, api=None)
        checker = orv.ObstacleReviewChecker(hass, entry)
        checker._mission = 685

        await checker.async_check(685)

        assert (checker.requests, checker.latest) == (0, None)

    @pytest.mark.asyncio
    async def test_an_answer_for_a_mission_that_is_no_longer_the_last(self, hass: Any) -> None:
        checker: orv.ObstacleReviewChecker

        async def _answer(blid: str, number: int) -> MissionImageReview:
            checker._mission = 686  # the next mission ended meanwhile
            return _review()

        api = cloud_client(get_mission_image_review=AsyncMock(side_effect=_answer))
        checker = orv.ObstacleReviewChecker(hass, _entry(hass, api=api))
        checker._mission = 685

        await checker.async_check(685)

        assert checker.latest is None

    def test_a_removed_listener_is_not_called(self, hass: Any) -> None:
        checker = orv.ObstacleReviewChecker(hass, _entry(hass, api=cloud_client()))
        seen: list[int] = []
        remove = checker.add_listener(lambda: seen.append(1))

        remove()
        remove()
        for listener in checker._listeners:
            listener()

        assert seen == []
