"""Tests for the device_tracker platform (v2.9.0 DEVICE-TRACKER).

Tier-aware location reporting: SMART robots get room-level granularity via
the shared _resolve_smart_tier_room_state() function (same source as
RoombaMissionProgress's current_room), EPHEMERAL robots get "Angedockt"/
"Unterwegs" only for now (room/zone detection extension point, currently
returning None — see _resolve_ephemeral_tier_room's docstring).
"""
from __future__ import annotations

from custom_components.roomba_plus.models import MapCapability
from tests.config_entries import make_entry
import math

from unittest.mock import MagicMock, patch

import pytest

from tests.clients import classic_client
from tests.entities import built
from tests.conftest import entry_mock, hass_mock
from types import SimpleNamespace
from unittest.mock import AsyncMock
from tests.runtime_data import runtime_data


def _make_tracker(map_capability_value: str = "smart"):
    """Build a minimal RoombaDeviceTracker with stubbed vacuum/entry state."""
    from custom_components.roomba_plus.device_tracker import RoombaDeviceTracker

    roomba = classic_client()
    roomba.master_state = {"state": {"reported": {}}}

    entry = make_entry()
    entry.runtime_data.map_capability = MapCapability(map_capability_value)

    tracker = RoombaDeviceTracker(roomba, "TESTBLID", entry)
    tracker.vacuum_state = {}
    tracker.hass = hass_mock()
    tracker.hass.config.language = "de"
    return tracker, roomba, entry


def _set_state(
    roomba, phase: str = "", pose: dict | None = None, error: int = 0
):
    reported: dict = {"cleanMissionStatus": {"phase": phase, "error": error}}
    if pose is not None:
        reported["pose"] = pose
    roomba.master_state = {"state": {"reported": reported}}


class TestLocationNameDockedFallback:
    """Docked/idle must always show the dock label, never "home"."""

    def test_docked_phase_shows_docked_label(self):
        tracker, roomba, _ = _make_tracker()
        _set_state(roomba, phase="charge")
        assert tracker.state == "Angedockt"

    def test_idle_empty_phase_shows_docked_label(self):
        tracker, roomba, _ = _make_tracker()
        _set_state(roomba, phase="")
        assert tracker.state == "Angedockt"


class TestLocationNameNullRegression:
    """v3.4.2 NULL-REGRESSION — cleanMissionStatus: null must not crash
    location_name, the same confirmed-real class of bug as bbrun/bin/cap
    elsewhere in this codebase (see test_edge_cases.py)."""

    def test_explicit_null_clean_mission_status_does_not_raise(self):
        tracker, roomba, _ = _make_tracker()
        roomba.master_state = {"state": {"reported": {"cleanMissionStatus": None}}}
        # Falls through to the empty-phase branch, same as a docked robot.
        assert tracker.state == "Angedockt"

    def test_docked_label_respects_language(self):
        tracker, roomba, _ = _make_tracker()
        tracker.hass.config.language = "en"
        _set_state(roomba, phase="charge")
        assert tracker.state == "Docked"

    def test_unknown_language_falls_back_to_english(self):
        tracker, roomba, _ = _make_tracker()
        tracker.hass.config.language = "ja"
        _set_state(roomba, phase="charge")
        assert tracker.state == "Docked"


class TestStoppedIsNotDocked:
    """#340 (@BookCatKid, j7): "Docked" for two hours beside the dock."""

    def test_a_mission_over_away_from_the_dock(self):
        tracker, roomba, _ = _make_tracker()
        roomba.master_state = {"state": {"reported": {
            "cleanMissionStatus": {"cycle": "none", "phase": "stop", "error": 0}}}}
        assert tracker.state == "Angehalten"

    @pytest.mark.parametrize(("room", "shown"), [("Kitchen", "Kitchen"), (None, "Angehalten")])
    def test_a_paused_robot_is_in_its_room(self, room, shown):
        tracker, roomba, _ = _make_tracker()
        roomba.master_state = {"state": {"reported": {
            "cleanMissionStatus": {"cycle": "clean", "phase": "stop", "error": 0}}}}
        with patch.object(tracker, "_resolve_room", return_value=room):
            assert tracker.state == shown


class TestLocaleLabelsCoverAllShippedTranslations:
    """de/en were the only tables filled in; the other six shipped
    locales (es/fr/it/nl/pl/pt) silently fell back to English state
    text regardless of the user's Home Assistant language."""

    def test_docked_label_in_polish(self):
        tracker, roomba, _ = _make_tracker()
        tracker.hass.config.language = "pl"
        _set_state(roomba, phase="charge")
        assert tracker.state == "Zadokowany"

    def test_stuck_label_in_polish(self):
        tracker, roomba, _ = _make_tracker()
        tracker.hass.config.language = "pl"
        _set_state(roomba, phase="stuck")
        assert tracker.state == "Utknął"

    def test_error_label_in_polish(self):
        tracker, roomba, _ = _make_tracker()
        tracker.hass.config.language = "pl"
        _set_state(roomba, phase="stop", error=1010)
        assert tracker.state == "Błąd"

    def test_active_fallback_label_in_polish(self):
        tracker, roomba, _ = _make_tracker(map_capability_value="ephemeral")
        tracker.hass.config.language = "pl"
        _set_state(roomba, phase="run")
        assert tracker.state == "Sprzątanie"

    def test_docked_label_in_spanish(self):
        tracker, roomba, _ = _make_tracker()
        tracker.hass.config.language = "es"
        _set_state(roomba, phase="charge")
        assert tracker.state == "Acoplado"

    def test_stuck_label_in_spanish(self):
        tracker, roomba, _ = _make_tracker()
        tracker.hass.config.language = "es"
        _set_state(roomba, phase="stuck")
        assert tracker.state == "Atascado"

    def test_error_label_in_spanish(self):
        tracker, roomba, _ = _make_tracker()
        tracker.hass.config.language = "es"
        _set_state(roomba, phase="stop", error=1010)
        assert tracker.state == "Error"

    def test_active_fallback_label_in_spanish(self):
        tracker, roomba, _ = _make_tracker(map_capability_value="ephemeral")
        tracker.hass.config.language = "es"
        _set_state(roomba, phase="run")
        assert tracker.state == "Limpiando"


class TestLocationNameSmartTier:
    """SMART-tier robots get room-level granularity, shared with
    RoombaMissionProgress's current_room via _resolve_smart_tier_room_state."""

    def test_returns_room_name_when_resolved(self):
        tracker, roomba, _ = _make_tracker(map_capability_value="smart")
        _set_state(roomba, phase="run")
        with patch(
            "custom_components.roomba_plus.sensor._resolve_smart_tier_room_state",
            return_value={"current_room": "Kitchen", "next_room": "Hallway"},
        ):
            assert tracker.state == "Kitchen"

    def test_falls_back_to_active_label_when_room_unknown(self):
        """No room resolved (e.g. no MTS mission, or estimates entirely
        unavailable) — must show the generic active-mission label, not
        None and not crash."""
        tracker, roomba, _ = _make_tracker(map_capability_value="smart")
        _set_state(roomba, phase="run")
        with patch(
            "custom_components.roomba_plus.sensor._resolve_smart_tier_room_state",
            return_value={},
        ):
            assert tracker.state == "Unterwegs"


class TestLocationNameEphemeralTier:
    """v2.9.0 — EPHEMERAL tier (e.g. the 980) must ALWAYS get a sensible
    state, even though room/zone detection isn't available yet. The
    extension point (_resolve_ephemeral_tier_room) currently always
    returns None — confirmed structurally limited for dense-MQTT-sampling
    robots — but the platform around it is fully tier-agnostic, ready for
    when that's fixed.
    """

    def test_active_mission_shows_generic_fallback_not_none(self):
        tracker, roomba, _ = _make_tracker(map_capability_value="ephemeral")
        _set_state(roomba, phase="run")
        assert tracker.state == "Unterwegs"

    def test_docked_shows_docked_label_same_as_smart_tier(self):
        tracker, roomba, _ = _make_tracker(map_capability_value="ephemeral")
        _set_state(roomba, phase="charge")
        assert tracker.state == "Angedockt"

    def test_extension_point_returns_none_today(self):
        """Documents current behaviour explicitly — once EPHEMERAL room/
        zone detection is fixed, only this function's return value
        should need to change."""
        tracker, roomba, entry = _make_tracker(map_capability_value="ephemeral")
        result = tracker._resolve_ephemeral_tier_room(entry.runtime_data)
        assert result is None


class TestExtraStateAttributes:
    """Raw pose (x_mm/y_mm) always exposed when available, regardless of
    tier — for users who want their own zone logic externally."""

    def test_pose_converted_cm_to_mm(self):
        """v2.9.0 units fix: pose.point.x/y is in centimetres, not
        millimetres — must be converted, matching POSE_POINT_CM_TO_MM."""
        tracker, roomba, entry = _make_tracker()
        entry.runtime_data.mission_timer_store = None
        _set_state(roomba, phase="charge", pose={"point": {"x": 120, "y": 45}})

        attrs = tracker.extra_state_attributes
        assert attrs["x_mm"] == 1200
        assert attrs["y_mm"] == 450

    def test_pose_in_the_maps_frame(self):
        """4.2.20 (I11): the maps swap the firmware's axes; the tracker
        publishes the swapped pair beside the raw one, so a card placing
        the robot on a map does not have to know."""
        tracker, roomba, entry = _make_tracker()
        entry.runtime_data.mission_timer_store = None
        _set_state(roomba, phase="charge", pose={"point": {"x": 120, "y": 45}})

        attrs = tracker.extra_state_attributes
        assert (attrs["map_x_mm"], attrs["map_y_mm"]) == (450, 1200)
        assert attrs["frame"] == "pose"

    def test_no_pose_data_omits_coordinates(self):
        tracker, roomba, entry = _make_tracker()
        entry.runtime_data.mission_timer_store = None
        _set_state(roomba, phase="charge", pose=None)

        attrs = tracker.extra_state_attributes
        assert "x_mm" not in attrs
        assert "y_mm" not in attrs
        assert "map_x_mm" not in attrs

    def test_room_and_next_room_exposed_during_active_smart_mission(self):
        tracker, roomba, entry = _make_tracker(map_capability_value="smart")
        mts = MagicMock()
        mts.mission_id = "m1"
        entry.runtime_data.mission_timer_store = mts
        _set_state(roomba, phase="run")

        with patch(
            "custom_components.roomba_plus.sensor._resolve_smart_tier_room_state",
            return_value={"current_room": "Kitchen", "next_room": "Hallway"},
        ):
            attrs = tracker.extra_state_attributes

        assert attrs["room"] == "Kitchen"
        assert attrs["next_room"] == "Hallway"

    def test_room_omitted_when_docked(self):
        """No active mission — room/next_room attributes must not appear
        at all (not even as None), since they're meaningless while docked."""
        tracker, roomba, entry = _make_tracker(map_capability_value="smart")
        mts = MagicMock()
        mts.mission_id = "m1"
        entry.runtime_data.mission_timer_store = mts
        _set_state(roomba, phase="charge")

        attrs = tracker.extra_state_attributes
        assert "room" not in attrs
        assert "next_room" not in attrs

    def test_room_omitted_when_no_mission_timer_store(self):
        tracker, roomba, entry = _make_tracker(map_capability_value="smart")
        entry.runtime_data.mission_timer_store = None
        _set_state(roomba, phase="run")

        attrs = tracker.extra_state_attributes
        assert "room" not in attrs


class TestNewStateFilter:
    def test_filters_on_mission_status_or_pose(self):
        tracker, _, _ = _make_tracker()
        assert tracker.new_state_filter({"cleanMissionStatus": {}}) is True
        assert tracker.new_state_filter({"pose": {}}) is True
        assert tracker.new_state_filter({"batPct": 50}) is False


class TestSourceType:
    def test_source_type_is_router(self):
        """ROUTER is the closest existing SourceType for a locally-
        determined, non-GPS data source — there is no dedicated 'robot
        odometry' source type in HA core."""
        from homeassistant.components.device_tracker import SourceType
        tracker, _, _ = _make_tracker()
        assert tracker.source_type == SourceType.ROUTER


class TestEntityRegistryEnabledDefault:
    """v2.10.3 — device tracker must be enabled by default.

    TrackerEntity.entity_registry_enabled_default returns False when both
    mac_address and device_info are None. Both are always None here:
    we use BLID for identity (no MAC), and TrackerEntity's own device_info
    is None by design ('device tracker entities should not create device
    registry entries'). Without _attr_entity_registry_enabled_default = True
    the entity is registered but disabled, invisible in the UI.

    Confirmed root cause of Thonno's field report: 'I don't seem to have
    that entity on my i7+' — the entity existed in the registry but was
    disabled by default on every installation regardless of robot tier.
    """

    def test_entity_registry_enabled_default_is_true(self):
        """entity_registry_enabled_default must return True on instances.
        HA's Entity base class mangles _attr_* keys internally, so the
        class-level __dict__ key name is not reliable to test — the
        property's runtime return value is what actually matters."""
        tracker, _, _ = _make_tracker()
        assert tracker.entity_registry_enabled_default is True

    def test_instance_entity_registry_enabled_default_is_true(self):
        tracker, _, _ = _make_tracker()
        assert tracker.entity_registry_enabled_default is True



class TestPrimeReadsItsPhaseFromTheShadow:
    """@chairstacker (#70): the tracker always said "Docked" on a Prime
    robot, whatever it was doing.

    `roomba_reported_state(self.vacuum)` returns `{}` when there is no
    local robot — which is every Prime entry — so the phase was always
    empty, the docked guard always matched, and `_resolve_room()`'s own
    Prime branch was unreachable.
    """

    @staticmethod
    def _tracker(phase):
        from types import SimpleNamespace

        from custom_components.roomba_plus.models import ConnectionType
        from custom_components.roomba_plus.device_tracker import (
            RoombaDeviceTracker,
        )

        tracker = built(RoombaDeviceTracker)
        tracker.vacuum = None
        tracker._prime_rooms = {}
        coordinator = SimpleNamespace(
            data={"ro-currentstate": {"cleanMissionStatus": {"phase": phase}}}
        )
        tracker.hass = hass_mock()
        tracker.hass.config.language = 'en'
        tracker._config_entry = make_entry()
        tracker._config_entry.runtime_data = runtime_data(
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_status_coordinator=coordinator,
        )
        return tracker

    def test_a_running_prime_robot_is_not_reported_as_docked(self):
        tracker = self._tracker("run")

        assert tracker.state != "Docked"

    def test_a_docked_prime_robot_still_is(self):
        tracker = self._tracker("charge")

        assert tracker.state == "Docked"


class TestTheRoomNameCacheRefillsWhenEmpty:
    """@chairstacker (#70 follow-up): the tracker reported rooms in a38
    and reported "Room 16" — the number, not the name.

    `async_added_to_hass` fetches the room list once, at setup. On a
    cold start the map bundle has usually not been built yet, so the
    cache stays empty and every room falls through to `Room {id}`
    forever.
    """

    @staticmethod
    def _tracker(cached):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.device_tracker import (
            RoombaDeviceTracker,
        )

        tracker = built(RoombaDeviceTracker)
        tracker._prime_rooms = dict(cached)
        tracker.hass = hass_mock()
        tracker._config_entry = entry_mock()
        tracker.async_write_ha_state = MagicMock()
        return tracker

    def test_an_empty_cache_triggers_a_refetch(self):
        tracker = self._tracker({})

        tracker._handle_prime_update()

        tracker.async_write_ha_state.assert_called_once()
        # On the entry since 4.5.0.
        tracker._config_entry.async_create_task.assert_called_once()

    def test_a_filled_cache_does_not(self):
        """A robot with named rooms must not refetch the list on every
        coordinator message."""
        tracker = self._tracker({"Kitchen": "MAP-1/16"})

        tracker._handle_prime_update()

        tracker.async_write_ha_state.assert_called_once()
        tracker.hass.async_create_task.assert_not_called()


class TestZonesReachTheTrackerCache:
    """@chairstacker (#70): the tracker showed nothing while a zone was
    being cleaned.

    He assumed the missing zone names from #47 were the cause. They are
    not. `available_rooms()` reads `rooms_metadata`, which carries rooms
    and not zones — so a zone-targeted mission produced a region id that
    matched nothing in the cache. This would still be empty if every
    zone on his map had a name.

    Two mechanisms, and an earlier fix covered only one of them.
    """

    @staticmethod
    def _tracker(rooms, zone_names):
        from unittest.mock import MagicMock, patch

        from custom_components.roomba_plus.device_tracker import (
            RoombaDeviceTracker,
        )

        tracker = built(RoombaDeviceTracker)
        tracker._prime_rooms = {}
        entry = make_entry()
        entry.runtime_data.prime_room_names = zone_names
        tracker._config_entry = entry
        tracker.hass = hass_mock()
        backend = MagicMock()
        backend.available_rooms = AsyncMock(return_value=dict(rooms))
        return tracker, backend, patch

    async def _refresh(self, rooms, zone_names):
        tracker, backend, patch = self._tracker(rooms, zone_names)
        with patch(
            "custom_components.roomba_plus.room_cleaning."
            "async_get_room_cleaning_backend",
            return_value=backend,
        ):
            await tracker._async_refresh_prime_rooms()
        return tracker._prime_rooms

    @pytest.mark.asyncio
    async def test_a_zone_reaches_the_cache(self):
        cache = await self._refresh(
            rooms={"Kitchen": "MAP/10"},
            zone_names={"101": "Guest Access Zone"},
        )

        assert cache.get("Guest Access Zone") == "101"

    @pytest.mark.asyncio
    async def test_rooms_win_a_name_collision(self):
        """A room's name comes from the map's own metadata; a zone's
        comes from whatever the last command called it."""
        cache = await self._refresh(
            rooms={"Kitchen": "MAP/10"},
            zone_names={"999": "Kitchen"},
        )

        assert cache["Kitchen"] == "MAP/10"

    @pytest.mark.asyncio
    async def test_rooms_still_arrive(self):
        """The zone merge must not disturb what already worked."""
        cache = await self._refresh(rooms={"Kitchen": "MAP/10"}, zone_names={})

        assert cache == {"Kitchen": "MAP/10"}


class TestAZoneCleanIsNamedToo:
    """@chairstacker (#64): during a zone mission the tracker read
    "Cleaning" — its fallback for "somewhere, unknown" — while his own
    diagnostics carried all seven zone names under
    `region_names.merged`.

    A timeline event has three place fields: `room` and `travel`, both
    keyed `region_id`, and `zone`, keyed `zone_id`. Only the first two
    were read, so a zone mission produced no id — and a name lookup
    with nothing to look up.

    Three rounds of explanation called this a protocol gap. It was a
    field nobody read, which is the same shape as `zone_layers` and
    `pd_state` this week.
    """

    @staticmethod
    def _resolve(event_kwargs, names):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.device_tracker import (
            RoombaDeviceTracker,
        )

        tracker = built(RoombaDeviceTracker)
        tracker._prime_rooms = names

        event = MagicMock()
        event.room = event_kwargs.get("room")
        event.travel = event_kwargs.get("travel")
        event.zone = event_kwargs.get("zone")
        report = MagicMock()
        report.event = [event]

        data = runtime_data()
        data.prime_coordinator = MagicMock()
        data.prime_coordinator.data = report
        return tracker._resolve_prime_room(data)

    @staticmethod
    def _zone(zone_id):
        from unittest.mock import MagicMock

        z = MagicMock()
        z.zone_id = zone_id
        return z

    @staticmethod
    def _room(region_id):
        from unittest.mock import MagicMock

        r = MagicMock()
        r.region_id = region_id
        return r

    def test_a_zone_event_resolves_to_its_name(self):
        """Zone 107 is the one his last recorded mission targeted."""
        name = self._resolve(
            {"room": None, "travel": None, "zone": self._zone("107")},
            {"Guest Access Zone": "107"},
        )

        assert name == "Guest Access Zone"

    def test_a_room_event_still_resolves(self):
        name = self._resolve(
            {"room": self._room("10"), "travel": None, "zone": None},
            {"Kitchen": "MAP/10"},
        )

        assert name == "Kitchen"

    def test_neither_present_resolves_nothing(self):
        assert self._resolve(
            {"room": None, "travel": None, "zone": None}, {"Kitchen": "10"}
        ) is None


class TestAStuckRobotDoesNotSayCleaning:
    """@utkjmitch's Combo (Y3-series) went `stuck` at 11:52, drained for six hours,
    declared battery-low, and stopped transmitting at 36%.

    Nine days later this entity still read "Cleaning" — because `stuck`
    is not a mission-end phase (correctly; the mission did not end) so
    it fell through to the active label, and because the last value any
    entity received stays until a new one arrives.

    Not added to MISSION_END_PHASES: that set means "the mission
    finished" and drives history and statistics. A stuck robot's mission
    did not finish. This is a display question.
    """

    def test_stuck_reports_stuck(self):
        tracker, roomba, _ = _make_tracker()
        tracker.hass.config.language = "en"
        _set_state(roomba, phase="stuck")

        assert tracker.state == "Stuck"

    def test_stuck_does_not_say_cleaning(self):
        """The regression itself, in his words."""
        tracker, roomba, _ = _make_tracker()
        tracker.hass.config.language = "en"
        _set_state(roomba, phase="stuck")

        assert tracker.state != "Cleaning"

    def test_a_running_mission_is_untouched(self):
        tracker, roomba, _ = _make_tracker(map_capability_value="ephemeral")
        tracker.hass.config.language = "en"
        _set_state(roomba, phase="run")

        assert tracker.state == "Cleaning"

    def test_docked_is_untouched(self):
        tracker, roomba, _ = _make_tracker()
        tracker.hass.config.language = "en"
        _set_state(roomba, phase="charge")

        assert tracker.state == "Docked"


class TestAnErrorIsNotAnArrival:
    """@utkjmitch: his robot finished a mission, drove home, aborted the
    final approach two inches short of a powered dock, and sat there
    flashing red with error 1010.

    `device_tracker` said **"Docked."**

    `stop` is a mission-end phase and a failed docking reports exactly
    that, so the entity concluded arrival from the mission having ended.
    Last week the same entity said "Cleaning" for nine days about a
    robot that had stopped transmitting: one root, states derived from
    what should follow rather than from what the robot reports.
    """

    def test_an_error_is_reported_as_an_error(self):
        tracker, roomba, _ = _make_tracker()
        tracker.hass.config.language = "en"
        _set_state(roomba, phase="stop", error=1010)

        assert tracker.state == "Error"

    def test_it_does_not_claim_docked(self):
        """The regression itself."""
        tracker, roomba, _ = _make_tracker()
        tracker.hass.config.language = "en"
        _set_state(roomba, phase="stop", error=1010)

        assert tracker.state != "Docked"

    def test_a_clean_dock_still_says_docked(self):
        """A mission that ended without error is an arrival."""
        tracker, roomba, _ = _make_tracker()
        tracker.hass.config.language = "en"
        _set_state(roomba, phase="charge", error=0)

        assert tracker.state == "Docked"

    def test_an_error_mid_mission_wins_over_the_room(self):
        tracker, roomba, _ = _make_tracker(map_capability_value="ephemeral")
        tracker.hass.config.language = "en"
        _set_state(roomba, phase="run", error=6)

        assert tracker.state == "Error"


class TestZonesReachTheNameCacheToo:
    """@chairstacker: rooms resolved to names, zones stayed as
    `Room 100`.

    The cache merges two sources — `available_rooms()` for rooms, and
    the flat `prime_room_names` for zones. The merge was correct. The
    **refetch gate** was not: it fired only while the cache was empty.

    Rooms arrive first, from map metadata. Zones arrive later, once a
    map build has filled `prime_room_names`. So the first room to land
    closed the gate, and no zone was ever picked up.
    """

    @staticmethod
    def _should_refetch(cached, flat, seen=frozenset()):
        """The gate, as the tracker evaluates it.

        Compares against the region ids the merge has SEEN, not against
        the cache. Two earlier versions of this fix got it wrong:

        - counting entries: `cached` is keyed by name and `flat` by
          region id, so two regions sharing a name made the flat table
          permanently larger
        - subtracting the cache: the merge legitimately skips unnamed
          regions and names a room already holds, so those stayed
          "missing" forever

        Both refetched on every coordinator message.
        """
        return not cached or bool({str(r) for r in flat} - seen)

    def test_rooms_present_but_zones_pending_still_refetches(self):
        """His exact state: eight rooms cached, zones now available."""
        cached = {f"Room {i}": str(i) for i in range(10, 18)}
        flat = {**{str(i): f"Room {i}" for i in range(10, 18)},
                "100": "Clean Kitchen", "101": "Testing Zone 01"}

        assert self._should_refetch(cached, flat, seen=set(map(str, range(10, 18))))

    def test_an_empty_cache_still_refetches(self):
        assert self._should_refetch({}, {})

    def test_a_complete_cache_does_not(self):
        """The behaviour the old gate was protecting: no refetch on
        every coordinator message once everything is known."""
        cached = {"Kitchen": "10", "Clean Kitchen": "100"}
        flat = {"10": "Kitchen", "100": "Clean Kitchen"}

        assert not self._should_refetch(cached, flat, seen={"10", "100"})

    def test_two_regions_sharing_a_name_settle(self):
        """The bug in the first fix: by count this stays true forever,
        because the cache can only hold one entry per name."""
        flat = {"10": "Kitchen", "11": "Kitchen"}
        cached = {"Kitchen": "MAP-A/10"}

        assert not self._should_refetch(cached, flat, seen={"10", "11"})


class TestTheDockWorkingIsNotTheRobotCleaning:
    """@chairstacker (#70, third round): the tracker showed "Docked" at
    the end of a mission and then flipped back to "Cleaning" minutes
    later, with the robot in its dock throughout.

    His CSV export dates every step. Mission ends 13:59:45 `hmPostMsn`,
    tracker "Docked". The dock then empties the bin and washes the pad --
    phase `padWash` at 14:01:15. The tracker reads "Cleaning" at
    14:04:34.358, two milliseconds before the `fin` mission event and
    171 ms before the vacuum entity goes `docked`.

    TWO CAUSES, and each test here covers one:

      * `padWash` was in none of the phase sets, so it fell through to
        the active branch -- which means "the robot is out somewhere on
        a mission", the one thing it was not.
      * `state` reads `prime_status_coordinator` while only
        `prime_coordinator` was subscribed, so the entity wrote nothing
        when the phase changed and everything when the map bundle
        happened to refresh. That is the three-minute gap, and why the
        flip looked untethered to any event.
    """

    def _tracker(self, phase: str):
        from types import SimpleNamespace

        from custom_components.roomba_plus.device_tracker import (
            RoombaDeviceTracker,
        )
        from custom_components.roomba_plus.models import ConnectionType

        tracker = built(RoombaDeviceTracker)
        tracker.vacuum = None
        tracker._prime_rooms = {}
        tracker.hass = hass_mock()
        tracker.hass.config.language = "en"
        tracker._config_entry = make_entry()
        tracker._config_entry.runtime_data = runtime_data(
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_status_coordinator=SimpleNamespace(
                data={"ro-currentstate": {"cleanMissionStatus": {"phase": phase}}}
            ),
        )
        return tracker

    def test_a_pad_wash_is_not_cleaning(self):
        """The exact phase from the export."""
        assert self._tracker("padWash").state != "Cleaning"

    def test_pad_dry_and_refill_are_not_either(self):
        for phase in ("padDry", "refill"):
            assert self._tracker(phase).state != "Cleaning", phase

    def test_the_dock_task_state_says_the_dock_is_busy(self):
        """Not folded into "Docked": a pad wash runs for minutes and is
        audible, so a state saying only "Docked" invites the opposite
        report."""
        assert self._tracker("padWash").state == "Dock busy"

    def test_a_real_mission_still_reads_as_active(self):
        """The negative control that matters. A gate wide enough to
        catch `padWash` must not also swallow a running mission."""
        assert self._tracker("run").state == "Cleaning"


class TestTheTrackerListensWhereItReads:
    """`state` derives from `prime_status_coordinator`. Subscribing only
    to `prime_coordinator` meant a phase change wrote nothing until an
    unrelated coordinator fired -- a three-minute lag in the export, and
    a rendered phase that had already ended.
    """

    @pytest.mark.asyncio
    async def test_it_subscribes_to_the_status_coordinator(self):

        from custom_components.roomba_plus.device_tracker import (
            RoombaDeviceTracker,
        )
        from custom_components.roomba_plus.models import ConnectionType

        status = MagicMock()
        status.async_add_listener.return_value = lambda: None
        rooms = MagicMock()
        rooms.async_add_listener.return_value = lambda: None

        tracker = built(RoombaDeviceTracker)
        tracker._prime_rooms = {}
        tracker.hass = hass_mock()
        tracker.async_on_remove = MagicMock()
        tracker._config_entry = make_entry()
        tracker._config_entry.runtime_data = runtime_data(
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_status_coordinator=status,
            prime_coordinator=rooms,
        )

        with patch.object(
            RoombaDeviceTracker, "_async_refresh_prime_rooms"
        ), patch(
            "custom_components.roomba_plus.entity.IRobotEntity"
            ".async_added_to_hass"
        ):
            await RoombaDeviceTracker.async_added_to_hass(tracker)

        assert status.async_add_listener.called, (
            "the coordinator `state` reads from was never subscribed"
        )
        assert rooms.async_add_listener.called, (
            "the room-name listener must survive; it answers a different "
            "question"
        )


# ── formerly tests/test_coverage_mid_gaps.py ────────────────────────────────────
#
# Mid-sized coverage gaps — quality scale, test-coverage (Silver).
#
# Error branches and fallbacks: bad cloud values, missing fields, foreign
# entities. Each test pins what the branch protects against.

def _tracker(prime_rooms=None):
    from custom_components.roomba_plus.device_tracker import RoombaDeviceTracker

    t = built(RoombaDeviceTracker)
    t._config_entry = make_entry()
    t.hass = MagicMock()
    t._prime_rooms = dict(prime_rooms or {})
    return t


class TestTrackerPrimeRooms:

    @pytest.mark.asyncio
    async def test_a_failing_room_refresh_is_recorded_not_raised(self, monkeypatch):
        from custom_components.roomba_plus import device_tracker as dt_mod, room_cleaning

        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend",
                            MagicMock(side_effect=RuntimeError("cloud down")))
        failures = []
        monkeypatch.setattr(dt_mod, "record_failure", lambda *a: failures.append(a))
        await _tracker()._async_refresh_prime_rooms()
        assert failures and failures[0][0] == "prime room names"

    def test_an_unnamed_region_shows_its_id(self):
        t = _tracker({"Kitchen": "map/3"})
        report = SimpleNamespace(event=[SimpleNamespace(room=SimpleNamespace(region_id="9"), zone=None)])
        data = runtime_data(prime_coordinator=SimpleNamespace(data=report))
        assert t._resolve_prime_room(data) == "Room 9"


class TestTrackerAreaResolution:

    def test_prime_room_resolves_through_its_segment(self, monkeypatch):
        from custom_components.roomba_plus import area_resolver
        from custom_components.roomba_plus.models import ConnectionType

        t = _tracker({"Kitchen": "map1/3"})
        t._config_entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        monkeypatch.setattr(area_resolver, "async_area_for_segment",
                            lambda _h, _e, seg: "kitchen" if seg == "rid_map1/3" else None)
        assert t._async_area_for("Kitchen") == "kitchen"

    def test_classic_room_resolves_through_the_cloud_region(self, monkeypatch):
        from custom_components.roomba_plus import area_resolver
        from custom_components.roomba_plus.models import ConnectionType

        t = _tracker()
        t._config_entry.runtime_data.connection_type = ConnectionType.LOCAL_PUSH
        t._config_entry.runtime_data.cloud_coordinator = MagicMock()
        t._config_entry.runtime_data.cloud_coordinator.regions = [
            {"name": "Hall", "pmap_id": "p1", "id": "2"},
            {"name": "Kitchen", "pmap_id": "p1", "id": "3"},
        ]
        monkeypatch.setattr(area_resolver, "async_area_for_segment",
                            lambda _h, _e, seg: "kitchen" if seg == "p1_3" else None)
        assert t._async_area_for("Kitchen") == "kitchen"

    def test_a_failing_resolution_gives_no_area(self, monkeypatch):
        from custom_components.roomba_plus import area_resolver
        from custom_components.roomba_plus.models import ConnectionType

        t = _tracker({"Kitchen": "map1/3"})
        t._config_entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        monkeypatch.setattr(area_resolver, "async_area_for_segment",
                            MagicMock(side_effect=RuntimeError("registry gone")))
        assert t._async_area_for("Kitchen") is None


class TestRequestedPosition:
    """4.3: a robot that publishes no pose gets the same four coordinates
    from the positions requested for the live map."""

    def _stream(self, x: float, y: float):
        from roombapy import RobotPosition
        from custom_components.roomba_plus.live_position import LivePositionStream

        stream = LivePositionStream(MagicMock(), MagicMock(), enabled=lambda: True)
        stream.latest = RobotPosition(x=x, y=y, theta=0.0, timestamp=1, source="request")
        return stream

    def _requested(self, x, y, *, turn_rad=None, options=None, umf=None, aligner=None):
        tracker, roomba, entry = _make_tracker()
        entry.runtime_data.mission_timer_store = None
        entry.runtime_data.live_position = self._stream(x, y)
        entry.runtime_data.live_position.turn_rad = turn_rad
        entry.runtime_data.cloud_coordinator = MagicMock()
        entry.runtime_data.cloud_coordinator.umf_data = umf
        entry.runtime_data.path_turn = None
        entry.runtime_data.umf_aligner = aligner
        entry.options = options or {}
        _set_state(roomba, phase="run", pose=None)
        return tracker.extra_state_attributes

    def test_metres_to_millimetres_both_frames(self):
        """Card #38 (@ojschumann, i8+): the map pair is the cloud map's
        frame, the one the cleaning map draws in -- not swapped like the
        robot's own pose. 4.3 to 4.7.0b15 swapped them."""
        attrs = self._requested(1.2, 0.45)
        assert (attrs["x_mm"], attrs["y_mm"]) == (1200, 450)
        assert (attrs["map_x_mm"], attrs["map_y_mm"]) == (1200, 450)
        assert attrs["position_source"] == "request"

    def test_turned_by_the_turn_the_cleaning_map_applies(self):
        attrs = self._requested(1.0, 0.5, turn_rad=math.pi / 2)
        assert (attrs["map_x_mm"], attrs["map_y_mm"]) == (-500, 1000)
        assert (attrs["x_mm"], attrs["y_mm"]) == (1000, 500)

    def test_without_the_cleaning_map_the_apps_turn_as_it_would_apply(self):
        """The map off: the turn it would take. @frnchfrgg's quarter, the
        numbers the cleaning map's own test draws (test_image,
        test_his_quarter_counter_clockwise_is_turned_back_clockwise)."""
        quarter = {"poses": {"orientation_rad": {
            "user_orientation_rad": 3.1454, "robot_orientation_rad": 4.7163,
        }}}
        attrs = self._requested(1.0, 0.0, umf=quarter)
        assert attrs["map_x_mm"] == pytest.approx(0, abs=1)
        assert attrs["map_y_mm"] == pytest.approx(-1000, abs=1)

    def test_a_fixed_angle_in_the_options_wins_over_the_apps(self):
        attrs = self._requested(1.0, 0.0, options={"live_path_turn": "180"})
        assert (attrs["map_x_mm"], attrs["map_y_mm"]) == (-1000, 0)

    def test_on_an_aligned_rooms_map_through_the_aligner(self):
        """The rooms map draws its rooms through the aligner once it has
        aligned; the robot goes the same way to land among them."""
        from types import SimpleNamespace

        aligner = SimpleNamespace(aligned=True, umf_to_pose=lambda x, y: (x + 500.0, -y))
        attrs = self._requested(1.2, 0.45, aligner=aligner)
        assert (attrs["map_x_mm"], attrs["map_y_mm"]) == (1700, -450)
        assert attrs["frame"] == "pose"

    def test_not_through_an_aligner_that_has_not_aligned(self):
        from types import SimpleNamespace

        aligner = SimpleNamespace(aligned=False, umf_to_pose=lambda x, y: None)
        attrs = self._requested(1.2, 0.45, aligner=aligner)
        assert (attrs["map_x_mm"], attrs["map_y_mm"]) == (1200, 450)
        # Card I18: said, not left to `position_source`.
        assert attrs["frame"] == "cloud_map"

    def test_the_shadow_pose_wins(self):
        tracker, roomba, entry = _make_tracker()
        entry.runtime_data.mission_timer_store = None
        entry.runtime_data.live_position = self._stream(9.0, 9.0)
        _set_state(roomba, phase="run", pose={"point": {"x": 120, "y": 45}})

        attrs = tracker.extra_state_attributes
        assert attrs["x_mm"] == 1200
        assert "position_source" not in attrs

    def test_nothing_without_a_position(self):
        tracker, roomba, entry = _make_tracker()
        entry.runtime_data.mission_timer_store = None
        entry.runtime_data.live_position = self._stream(1.0, 1.0)
        entry.runtime_data.live_position.latest = None
        _set_state(roomba, phase="run", pose=None)
        assert "x_mm" not in tracker.extra_state_attributes

    @pytest.mark.asyncio
    async def test_written_on_each_requested_position(self):
        tracker, roomba, entry = _make_tracker()
        stream = self._stream(1.0, 1.0)
        entry.runtime_data.live_position = stream
        entry.runtime_data.connection_type = None
        tracker.async_on_remove = MagicMock()
        tracker.async_write_ha_state = MagicMock()
        await tracker.async_added_to_hass()
        for listener in stream._listeners:
            listener(stream.latest)
        tracker.async_write_ha_state.assert_called_once()


def test_the_room_is_the_one_of_the_map_the_robot_is_on():
    """#321: the cache holds the map chosen in Home Assistant."""
    from types import SimpleNamespace

    from custom_components.roomba_plus.device_tracker import RoombaDeviceTracker
    from custom_components.roomba_plus.models import RoombaData

    data = RoombaData(blid="0123456789ABCDEF")
    data.last_known_map_id = "M2"
    data.prime_room_names_by_map = {"M1": {"10": "Dining Room"}, "M2": {"10": "Master Bedroom"}}
    data.prime_coordinator = SimpleNamespace(data=SimpleNamespace(
        event=[SimpleNamespace(room=SimpleNamespace(region_id="10"))]))
    entry = make_entry(runtime_data=data, options={}, entry_id="E", title="R")
    tracker = RoombaDeviceTracker(None, "0123456789ABCDEF", entry)
    tracker._prime_rooms = {"Dining Room": "M1/10"}
    assert tracker._resolve_prime_room(data) == "Master Bedroom"
