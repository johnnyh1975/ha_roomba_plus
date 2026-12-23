"""Cloud-synced maintenance consumables.

All four consumables (filter, main brush, side brush, Clean Base bag)
read iRobot's own per-part counters when the account serves them, and
fall back to the same local reset-baseline/threshold estimate when it
does not. Replacements recorded here are pushed back to iRobot so the
app and this integration agree.

Every payload here is a real capture from an i3+ (sku i355640, firmware
daredevil+2.6.0) — see tests/fixtures/irobot_parts_i3plus.json.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from roombapy_prime import ClassicRestClient
from roombapy_prime.auth import CloudCredentials
from custom_components.roomba_plus.const import (
    IROBOT_PART_ROLE_CLEAN_BASE_BAG,
    IROBOT_PART_ROLE_FILTER,
    IROBOT_PART_ROLE_MAIN_BRUSH,
    IROBOT_PART_ROLE_SIDE_BRUSH,
    part_role,
)
from custom_components.roomba_plus.maintenance_store import MaintenanceStore

FIXTURES = Path(__file__).parent / "fixtures"


def _parts() -> list[dict]:
    with open(FIXTURES / "irobot_parts_i3plus.json", encoding="utf-8") as f:
        return json.load(f)["parts"]


def _hydrated(current_hr: int = 300) -> MaintenanceStore:
    store = MaintenanceStore()
    store.hydrate_from_cloud_parts(_parts(), current_hr)
    return store


class TestRoleLookup:
    def test_every_fixture_part_resolves_to_a_role(self):
        roles = {part_role(p["part_id"]) for p in _parts()}
        assert roles == {
            IROBOT_PART_ROLE_FILTER,
            IROBOT_PART_ROLE_SIDE_BRUSH,
            IROBOT_PART_ROLE_MAIN_BRUSH,
            IROBOT_PART_ROLE_CLEAN_BASE_BAG,
        }

    def test_side_brush_is_part_36(self):
        """Field-confirmed, not inferred: @mdarocha replaced the side brush
        and confirmed it in iRobot's app, and 36 is the id that reset."""
        assert part_role("36") == IROBOT_PART_ROLE_SIDE_BRUSH


class TestTheJSeriesParts:
    """4.3.2, @msva17's j9+: its parts are 46/47/48 and 139, read off the
    app against the attributes."""

    _J9 = [
        {"part_id": "139", "count_type": "minutes", "count_used": None,
         "count_remaining": None, "minutes_remaining": None, "counter": None},
        {"part_id": "48", "count_type": "minutes", "count_used": 12042,
         "count_remaining": 6720, "minutes_remaining": 6720, "counter": None},
        {"part_id": "47", "count_type": "minutes", "count_used": None,
         "count_remaining": None, "minutes_remaining": None, "counter": None},
        {"part_id": "46", "count_type": "minutes", "count_used": 6608,
         "count_remaining": 0, "minutes_remaining": 0, "counter": 100},
    ]

    def test_each_part_has_its_role(self):
        assert {p["part_id"]: part_role(p["part_id"]) for p in self._J9} == {
            "139": IROBOT_PART_ROLE_CLEAN_BASE_BAG,
            "48": IROBOT_PART_ROLE_MAIN_BRUSH,
            "47": IROBOT_PART_ROLE_SIDE_BRUSH,
            "46": IROBOT_PART_ROLE_FILTER,
        }

    def test_the_app_screen_is_reproduced(self):
        """"~112 HRS LEFT" on the brushes; the filter used up."""
        store = MaintenanceStore()
        store.hydrate_from_cloud_parts(self._J9, 1556)
        assert store.cloud_remaining_hours(IROBOT_PART_ROLE_MAIN_BRUSH) == 112
        assert store.cloud_remaining_hours(IROBOT_PART_ROLE_FILTER) == 0


class TestEveryClassicSeries:
    """#308 (@cburrell16, i7+): its filter and brushes, 6/7/8, had no role,
    so a reset never reached the iRobot app."""

    #: Diagnostics against the app's screen, the same moment.
    _I7 = [
        {"part_id": pid, "count_type": "minutes", "counter_category": "replacement",
         "count_used": used, "count_remaining": left, "minutes_remaining": left}
        for pid, used, left in (("6", 3600, 0), ("7", 9000, 0), ("8", 9685, 8940), ("139", 587, 1140))
    ]

    def test_the_i7_screen_is_reproduced(self):
        store = MaintenanceStore()
        store.hydrate_from_cloud_parts(self._I7, 1500)
        assert {role: store.cloud_remaining_hours(role) for role in (
            IROBOT_PART_ROLE_FILTER, IROBOT_PART_ROLE_SIDE_BRUSH,
            IROBOT_PART_ROLE_MAIN_BRUSH, IROBOT_PART_ROLE_CLEAN_BASE_BAG,
        )} == {
            IROBOT_PART_ROLE_FILTER: 0, IROBOT_PART_ROLE_SIDE_BRUSH: 0,
            IROBOT_PART_ROLE_MAIN_BRUSH: 149, IROBOT_PART_ROLE_CLEAN_BASE_BAG: 19,
        }

    @pytest.mark.parametrize("ids", [
        # iRobot's parts catalogue, per model: filter, side brush, brushes.
        ("1", "2", "3"), ("6", "7", "8"), ("11", "12", "13"), ("20", "21", "22"),
        ("25", "26", "27"), ("30", "31", "32"), ("35", "36", "37"),
        ("46", "47", "48"), ("56", "57", "58"), ("68", "67", "69"),
    ])
    def test_the_catalogues_three_parts(self, ids):
        assert [part_role(i) for i in ids] == [
            IROBOT_PART_ROLE_FILTER, IROBOT_PART_ROLE_SIDE_BRUSH, IROBOT_PART_ROLE_MAIN_BRUSH,
        ]

    @pytest.mark.parametrize("other", ["4", "9", "10", "135", "706", "16", None])
    def test_wheels_sensors_and_pads_are_none_of_them(self, other):
        assert part_role(other) is None


class TestCloudRemainingHours:
    @pytest.mark.parametrize(
        ("role", "expected_hours"),
        [
            (IROBOT_PART_ROLE_CLEAN_BASE_BAG, 12),   # part 139: 720 min
            (IROBOT_PART_ROLE_FILTER, 30),           # part 35: 1800 min
            (IROBOT_PART_ROLE_SIDE_BRUSH, 99),       # part 36: 5940 min
            (IROBOT_PART_ROLE_MAIN_BRUSH, 18),       # part 37: 1080 min
        ],
    )
    def test_converts_cloud_minutes_to_hours(self, role, expected_hours):
        assert _hydrated().cloud_remaining_hours(role) == expected_hours

    def test_none_for_role_the_robot_does_not_report(self):
        store = MaintenanceStore()
        store.hydrate_from_cloud_parts(
            [p for p in _parts() if p["part_id"] != "36"], 300
        )
        assert store.cloud_remaining_hours(IROBOT_PART_ROLE_SIDE_BRUSH) is None

    def test_none_before_any_hydration(self):
        assert MaintenanceStore().cloud_remaining_hours(
            IROBOT_PART_ROLE_FILTER
        ) is None

    def test_none_when_counter_is_not_minute_based(self):
        """A non-minute counter cannot be divided into hours, so it must
        report nothing rather than a wrong number."""
        odd = dict(_parts()[0])
        odd["count_type"] = "missions"
        store = MaintenanceStore()
        store.hydrate_from_cloud_parts([odd], 300)
        assert store.cloud_remaining_hours(part_role(odd["part_id"])) is None

    def test_part_lookup_returns_the_record(self):
        rec = _hydrated().cloud_part_by_role(IROBOT_PART_ROLE_FILTER)
        assert rec is not None
        assert rec["part_id"] == "35"
        assert rec["role"] == IROBOT_PART_ROLE_FILTER


class TestSetRobotPartCounter:
    """The write contract, confirmed live against the API.

    Static analysis of the app suggested PUT with a flat {"part_id": ...}
    body; both are wrong. PUT/PATCH are unrouted (403), and the flat body
    is accepted with 200 but silently applies nothing (num_parts 0).

    The request lives in roombapy-prime since 4.3 (ClassicRestClient),
    which pins the bytes and the signature itself. What stays pinned here
    is the part this integration relies on.
    """

    def _api(self) -> tuple[ClassicRestClient, AsyncMock]:
        api = ClassicRestClient(
            MagicMock(),
            "https://auth3.example.invalid",
            CloudCredentials(
                access_key_id="AK", secret_key="SK", session_token="ST",
                cognito_id="us-east-1:abc",
            ),
        )
        posted = AsyncMock(return_value={"num_parts": 1, "parts": [
            {"part_id": "35", "counter": 0}]})
        api._request = posted  # type: ignore[method-assign]
        return api, posted

    @pytest.mark.asyncio
    async def test_posts_the_array_form_with_counter(self):
        api, posted = self._api()
        await api.set_robot_part_counter("BLID1", "35", 0)

        method, url = posted.await_args.args
        assert method == "POST"
        assert url == "https://auth3.example.invalid/v1/robots/BLID1/parts"
        # The array form is the only one the API applies, sent compact.
        assert posted.await_args.kwargs["body"] == {"parts": [{"part_id": "35", "counter": 0}]}
        assert posted.await_args.kwargs["compact_body"] is True

    @pytest.mark.asyncio
    async def test_coerces_part_id_and_counter_types(self):
        api, posted = self._api()
        await api.set_robot_part_counter("BLID1", 35, True)  # type: ignore[arg-type]
        entry = posted.await_args.kwargs["body"]["parts"][0]
        assert entry["part_id"] == "35"
        assert entry["counter"] == 1

    @pytest.mark.asyncio
    async def test_non_dict_response_becomes_empty_dict(self):
        api, posted = self._api()
        posted.return_value = ["unexpected"]
        assert await api.set_robot_part_counter("BLID1", "35", 0) == {}

    def test_every_caller_writes_zero(self):
        """The integration only ever records a replacement: 0 percent
        used. The old client defaulted to 0; the library's method takes
        the value explicitly, so each caller must pass it."""
        import ast
        import pathlib

        calls = []
        for path in pathlib.Path("custom_components/roomba_plus").glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "set_robot_part_counter"
                ):
                    calls.append((path.name, ast.unparse(node.args[-1])))
        assert calls, "no caller found -- the check would pass vacuously"
        assert all(last == "0" for _name, last in calls), calls


class TestPushResetToCloud:
    def _data(self, store: MaintenanceStore | None, *, cloud: bool = True):
        data = MagicMock()
        data.blid = "BLID1"
        data.maintenance_store = store
        if cloud:
            data.cloud_coordinator.api.set_robot_part_counter = AsyncMock(
                return_value={"num_parts": 1}
            )
            data.cloud_coordinator.async_request_refresh = AsyncMock()
        else:
            data.cloud_coordinator = None
        return data

    @pytest.mark.asyncio
    async def test_filter_reset_pushes_the_mapped_part_id(self):
        from custom_components.roomba_plus.services import (
            _async_push_part_reset_to_cloud,
        )
        data = self._data(_hydrated())
        await _async_push_part_reset_to_cloud(MagicMock(), data, "filter")

        data.cloud_coordinator.api.set_robot_part_counter.assert_awaited_once_with(
            "BLID1", "35", 0
        )
        data.cloud_coordinator.async_request_refresh.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_brush_reset_maps_to_the_main_brushes(self):
        from custom_components.roomba_plus.services import (
            _async_push_part_reset_to_cloud,
        )
        data = self._data(_hydrated())
        await _async_push_part_reset_to_cloud(MagicMock(), data, "brush")
        data.cloud_coordinator.api.set_robot_part_counter.assert_awaited_once_with(
            "BLID1", "37", 0
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("part", ["battery", "pad"])
    async def test_parts_with_no_cloud_counter_are_skipped(self, part):
        from custom_components.roomba_plus.services import (
            _async_push_part_reset_to_cloud,
        )
        data = self._data(_hydrated())
        await _async_push_part_reset_to_cloud(MagicMock(), data, part)
        data.cloud_coordinator.api.set_robot_part_counter.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_cloud_configured_is_a_silent_no_op(self):
        from custom_components.roomba_plus.services import (
            _async_push_part_reset_to_cloud,
        )
        data = self._data(_hydrated(), cloud=False)
        await _async_push_part_reset_to_cloud(MagicMock(), data, "filter")  # must not raise

    @pytest.mark.asyncio
    async def test_unhydrated_store_is_a_no_op(self):
        from custom_components.roomba_plus.services import (
            _async_push_part_reset_to_cloud,
        )
        data = self._data(MaintenanceStore())
        await _async_push_part_reset_to_cloud(MagicMock(), data, "filter")
        data.cloud_coordinator.api.set_robot_part_counter.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_cloud_failure_does_not_propagate(self):
        """The local reset is already saved by the caller, so a cloud
        outage must not turn a successful user action into an error."""
        from custom_components.roomba_plus.services import (
            _async_push_part_reset_to_cloud,
        )
        data = self._data(_hydrated())
        data.cloud_coordinator.api.set_robot_part_counter = AsyncMock(
            side_effect=RuntimeError("cloud down")
        )
        await _async_push_part_reset_to_cloud(MagicMock(), data, "filter")
        data.cloud_coordinator.async_request_refresh.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_accepted_but_applied_nothing_is_treated_as_failure(self):
        """num_parts 0 is a 200 that changed nothing — it must not be
        reported as a successful reset, and must not trigger a refresh."""
        from custom_components.roomba_plus.services import (
            _async_push_part_reset_to_cloud,
        )
        data = self._data(_hydrated())
        data.cloud_coordinator.api.set_robot_part_counter = AsyncMock(
            return_value={"num_parts": 0, "parts": {}}
        )
        await _async_push_part_reset_to_cloud(MagicMock(), data, "filter")
        data.cloud_coordinator.async_request_refresh.assert_not_awaited()


class TestAResetTheAppWillNotShow:
    """#308: it was a debug line at most, and went unnoticed for weeks."""

    async def _reset(self, caplog, parts, *, result=None, error=None):
        from custom_components.roomba_plus.services import _async_push_part_reset_to_cloud

        store = MaintenanceStore()
        store.hydrate_from_cloud_parts(parts, 300)
        data = MagicMock(blid="BLID1", maintenance_store=store)
        data.cloud_coordinator.api.set_robot_part_counter = AsyncMock(
            return_value=result, side_effect=error)
        data.cloud_coordinator.async_request_refresh = AsyncMock()
        caplog.clear()
        await _async_push_part_reset_to_cloud(MagicMock(), data, "filter")
        return [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]

    @pytest.mark.asyncio
    async def test_it_is_said_in_the_log(self, caplog):
        unknown = {"part_id": "901", "count_type": "minutes", "counter_category": "replacement"}
        [line] = await self._reset(caplog, [unknown])
        assert "901" in line and "filter" in line
        assert len(await self._reset(caplog, _parts(), error=RuntimeError("down"))) == 1
        assert len(await self._reset(caplog, _parts(), result={"num_parts": 0})) == 1

    @pytest.mark.asyncio
    async def test_the_ordinary_cases_say_nothing(self, caplog):
        """No parts in the account, a part the cloud does not count, and a
        pad counted in missions beside it; and a reset that arrived."""
        assert await self._reset(caplog, []) == []
        others = [p for p in _parts() if p["part_id"] != "35"]
        pad = {"part_id": "135", "count_type": "missions", "counter_category": "replacement"}
        assert await self._reset(caplog, [*others, pad]) == []
        assert await self._reset(caplog, _parts(), result={"num_parts": 1}) == []


class TestSensorsPreferCloud:
    def _sensor(self, key, store, run_stats=None, options=None):
        from custom_components.roomba_plus.sensor_core import SENSORS, RoombaSensor

        desc = next(d for d in SENSORS if d.key == key)
        sensor = RoombaSensor.__new__(RoombaSensor)
        sensor.entity_description = desc
        entry = MagicMock()
        entry.options = options or {}
        entry.runtime_data.maintenance_store = store
        sensor._config_entry = entry
        sensor._attr_run_stats = run_stats or {}
        # A PER-INSTANCE subclass, not `type(sensor).run_stats = ...`: that
        # replaced RoombaSensor.run_stats for every test that ran after this
        # one, which then read hr=30 from here instead of their own state.
        sensor.__class__ = type(
            "_RunStatsSensor", (type(sensor),),
            {"run_stats": property(lambda s: run_stats or {})},
        )
        return sensor

    def test_filter_sensor_reports_the_cloud_hours(self):
        assert self._sensor("filter_remaining_hours", _hydrated()).native_value == 30

    def test_brush_sensor_reports_the_main_brush_cloud_hours(self):
        assert self._sensor("brush_remaining_hours", _hydrated()).native_value == 18

    def test_side_brush_sensor_prefers_cloud(self):
        assert self._sensor(
            "part_edge_brush", _hydrated()
        ).native_value == 99

    def test_bag_sensor_prefers_cloud(self):
        assert self._sensor(
            "part_dirt_bag", _hydrated()
        ).native_value == 12

    def test_side_brush_and_bag_fall_back_to_local_estimate_without_cloud(self):
        empty = MaintenanceStore()
        from custom_components.roomba_plus.const import (
            DEFAULT_CLEAN_BASE_BAG_HOURS, DEFAULT_SIDE_BRUSH_HOURS,
        )
        assert self._sensor("part_edge_brush", empty).native_value == DEFAULT_SIDE_BRUSH_HOURS
        assert self._sensor("part_dirt_bag", empty).native_value == DEFAULT_CLEAN_BASE_BAG_HOURS

    def test_filter_falls_back_to_local_estimate_without_cloud(self):
        """Robots whose account serves no parts data must keep the
        behaviour they had before any of this existed."""
        store = MaintenanceStore()
        store.filter_reset_hr = 10
        value = self._sensor(
            "filter_remaining_hours", store,
            run_stats={"hr": 30}, options={"filter_threshold_hours": 60},
        ).native_value
        assert value == 40  # 60 - (30 - 10)
