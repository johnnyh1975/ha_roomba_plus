"""Room-targeted cleaning backends, both generations."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.conftest import robot_mock, hass_mock, entry_mock
from types import SimpleNamespace
from homeassistant.exceptions import ServiceValidationError
from custom_components.roomba_plus import room_cleaning as rc


class TestBackendSelection:
    """Which backend a robot gets — and None as a real answer.

    None replaces the old `map_capability == SMART` gate, which was a
    Classic-shaped question: has_smart_map() looks for a "pmaps" key and
    Prime robots report "p2maps", so every Prime robot failed it even
    after room cleaning was confirmed working on real hardware.

    Redefining that flag was the obvious fix and the wrong one — it is
    read in 32 places across seven modules, many of them Classic cloud
    paths that do not exist for Prime. "Is there a backend" answers the
    narrow question directly and cannot be misread at 32 call sites."""

    def _entry(self, *, connection_type, prime_robot=None, prime_rest=None,
               map_capability=None, has_cloud=False):
        entry = entry_mock()
        entry.runtime_data.connection_type = connection_type
        entry.runtime_data.prime_robot = prime_robot
        entry.runtime_data.prime_rest = entry.runtime_data.prime_robot
        entry.runtime_data.map_capability = map_capability
        entry.runtime_data.has_cloud = has_cloud
        return entry

    def test_a_prime_robot_gets_the_prime_backend(self):
        """The case the old gate could never satisfy."""
        from custom_components.roomba_plus.models import ConnectionType
        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
            async_get_room_cleaning_backend,
        )

        entry = self._entry(
            connection_type=ConnectionType.CLOUD_ONLY, prime_robot=MagicMock()
        )

        assert isinstance(async_get_room_cleaning_backend(entry), PrimeRoomCleaning)

    def test_a_smart_classic_robot_still_gets_one(self):
        """Existing behaviour must not change while adding the new path."""
        from custom_components.roomba_plus.models import ConnectionType, MapCapability
        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
            async_get_room_cleaning_backend,
        )

        entry = self._entry(
            connection_type=ConnectionType.LOCAL_PUSH,
            map_capability=MapCapability.SMART,
            has_cloud=True,
        )

        assert isinstance(async_get_room_cleaning_backend(entry), ClassicRoomCleaning)

    def test_a_classic_robot_without_smart_maps_gets_none(self):
        """A 600-series robot genuinely cannot clean a named room."""
        from custom_components.roomba_plus.models import ConnectionType, MapCapability
        from custom_components.roomba_plus.room_cleaning import (
            async_get_room_cleaning_backend,
        )

        entry = self._entry(
            connection_type=ConnectionType.LOCAL_PUSH,
            map_capability=MapCapability.EPHEMERAL,
            has_cloud=True,
        )

        assert async_get_room_cleaning_backend(entry) is None

    def test_a_smart_classic_robot_without_cloud_still_gets_one(self):
        """CORRECTED from an earlier draft of this test, which asserted
        the opposite and was wrong.

        Room names live in config_entry.options (smart_zone_data); the
        cloud coordinator only ENRICHES that list. Requiring cloud here
        would lock out every Classic user running without credentials --
        a real configuration, and one the gate this replaced allowed.

        Three existing service tests caught it, which is the reason the
        old gate's exact shape was worth preserving rather than
        tightening on the way past."""
        from custom_components.roomba_plus.models import ConnectionType, MapCapability
        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
            async_get_room_cleaning_backend,
        )

        entry = self._entry(
            connection_type=ConnectionType.LOCAL_PUSH,
            map_capability=MapCapability.SMART,
            has_cloud=False,
        )

        assert isinstance(async_get_room_cleaning_backend(entry), ClassicRoomCleaning)


class TestPrimeRoomCleaning:
    """The Prime backend, against the payload shape confirmed on real
    hardware (DaRealGuGu: the robot travelled to the named room and
    cleaned it)."""

    @staticmethod
    def _room(room_id, name):
        """MagicMock(name=...) sets the MOCK's name, not a `name`
        attribute -- a trap that silently produces a mock repr where a
        room name was expected."""
        room = MagicMock(room_id=room_id)
        room.name = name
        return room

    def _backend(self, *, rooms=None, maps=None, current_map=None):
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        robot = MagicMock()
        robot.get_active_map_versions = AsyncMock(
            return_value=maps if maps is not None else [{"p2map_id": "MAP-1"}]
        )
        map_data = MagicMock()
        map_data.rooms_metadata = rooms if rooms is not None else [
            self._room("12", "Kitchen"),
            self._room("13", "Living room"),
        ]
        robot.get_map_metadata = AsyncMock(return_value=map_data)
        robot.send_routine_command_via_cmd_topic = AsyncMock()

        data = MagicMock(blid="BLID123", prime_robot=robot, prime_rest=robot)
        data.prime_status_coordinator.data = (
            {"ro-currentstate": {"cleanMissionStatus": {"p2mapId": current_map}}}
            if current_map else {}
        )
        return PrimeRoomCleaning(data), robot

    @pytest.mark.asyncio
    @pytest.mark.parametrize("published", [False, True])
    async def test_region_publish_failure_reaches_the_caller(self, monkeypatch, published):
        """A missing PUBACK fails the action and leaves its mission plan alone."""
        from homeassistant.exceptions import HomeAssistantError
        from custom_components.roomba_plus.models import ConnectionType, RoombaData
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        robot = SimpleNamespace(send_routine_command_via_cmd_topic=AsyncMock(return_value=published))
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=robot, prime_rest=robot,
            connection_type=ConnectionType.CLOUD_ONLY,
        )
        entry = SimpleNamespace(runtime_data=data, options={})
        backend = PrimeRoomCleaning(data, entry)
        plan = MagicMock()
        monkeypatch.setattr(backend, "_note_mission_plan", plan)

        async def send():
            await backend.clean_rooms(
                ["MAP-1/12"], ordered=False, operating_mode=[2],
            )

        if published:
            await send()
            plan.assert_called_once_with("MAP-1", ["12"])
        else:
            with pytest.raises(HomeAssistantError) as err:
                await send()
            assert err.value.translation_key == "command_not_delivered"
            assert err.value.translation_placeholders == {"command": "start (regions)"}
            plan.assert_not_called()
        robot.send_routine_command_via_cmd_topic.assert_awaited_once()
        assert data.sent_commands[-1]["ok"] is published

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("options", "top", "params"), [
        ({}, {"ordered": 1}, [None, None]),
        ({"ordered": False}, {"ordered": 0}, [None, None]),
        ({"two_pass": [True, False]}, {"ordered": 1}, [{"twoPass": True}, {"twoPass": False}]),
        ({"smart_scrub": [True], "operating_mode": [4, 4]}, {"ordered": 1},
         [{"operatingMode": 4, "swScrub": 1}, {"operatingMode": 4}]),
        ({"pad_wetness": [2, None], "operating_mode": [32, 2]}, {"ordered": 1},
         [{"operatingMode": 32, "padWetness": {"padPlate": 2}}, {"operatingMode": 2}]),
    ])
    @pytest.mark.parametrize("rooms", [["MAP-1/12", "MAP-1/13"], ["12", "13"]])
    async def test_each_option_of_a_room_clean_reaches_the_robot(self, options, top, params, rooms):
        """clean_rooms hands its options on to the command, for ids
        with their map and for bare ids on a robot with one map: two
        separate hand-overs (mutmut, room_cleaning: ordered, two_pass
        and smart_scrub could be dropped on either and no test noticed).
        The builder's own tests hold the shape; this holds the
        hand-over."""
        from custom_components.roomba_plus.models import ConnectionType, RoombaData
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        robot = SimpleNamespace(
            send_routine_command_via_cmd_topic=AsyncMock(return_value=True),
            get_active_map_versions=AsyncMock(return_value=[{"p2map_id": "MAP-1"}]),
        )
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=robot, prime_rest=robot,
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_status_coordinator=SimpleNamespace(
                data={"classic": {"cap": {"ppWetLvl": 3}}},
            ),
        )
        backend = PrimeRoomCleaning(data, SimpleNamespace(runtime_data=data, options={}))

        await backend.clean_rooms(rooms, **options)

        sent = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert {k: sent[k] for k in top} == top
        assert (sent["robot_id"], sent["p2map_id"]) == ("0123456789ABCDEF", "MAP-1")
        assert [r.get("params") for r in sent["regions"]] == params
        # Our side of the wire, for diagnostics: what went out.
        assert data.sent_commands[-1]["verb"] == "start (regions)"
        assert data.sent_commands[-1]["ok"] is True
        assert "MAP-1" in str(data.sent_commands[-1]["payload"])

    @pytest.mark.asyncio
    async def test_the_mission_plan_names_a_zone_by_its_bare_id(self, monkeypatch):
        """The robot reports a zone as `7`; a plan carrying our `zid_`
        marker would never match it (mutmut, room_cleaning: the source
        check below sees the strip, not that it happens)."""
        from custom_components.roomba_plus.models import ConnectionType, RoombaData
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        robot = SimpleNamespace(send_routine_command_via_cmd_topic=AsyncMock(return_value=True))
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=robot, prime_rest=robot,
            connection_type=ConnectionType.CLOUD_ONLY,
        )
        backend = PrimeRoomCleaning(data, SimpleNamespace(runtime_data=data, options={}))
        plan = MagicMock()
        monkeypatch.setattr(backend, "_note_mission_plan", plan)

        await backend.clean_rooms(["MAP-1/12", "MAP-1/zid_7"])

        plan.assert_called_once_with("MAP-1", ["12", "7"])
        regions = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()["regions"]
        assert [(r["region_id"], r["type"]) for r in regions] == [("12", "rid"), ("7", "zid")]

    @pytest.mark.asyncio
    async def test_a_robot_updating_its_map_is_not_sent_rooms(self):
        """notReady 67: the ids may be about to change, so nothing goes
        and the user is told why (mutmut, room_cleaning: the reason's
        key could be lost and no test noticed)."""
        from homeassistant.exceptions import ServiceValidationError
        from custom_components.roomba_plus.const import MAP_UPDATING_NOT_READY
        from custom_components.roomba_plus.models import ConnectionType, RoombaData
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        robot = SimpleNamespace(send_routine_command_via_cmd_topic=AsyncMock(return_value=True))
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=robot, prime_rest=robot,
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_status_coordinator=SimpleNamespace(data={"ro-currentstate": {
                "cleanMissionStatus": {"notReady": MAP_UPDATING_NOT_READY}}}),
        )
        backend = PrimeRoomCleaning(data, SimpleNamespace(runtime_data=data, options={}))

        with pytest.raises(ServiceValidationError) as err:
            await backend.clean_rooms(["MAP-1/12"])

        assert (err.value.translation_domain, err.value.translation_key) == (
            "roomba_plus", "map_updating")
        robot.send_routine_command_via_cmd_topic.assert_not_awaited()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("on_map", "offered", "zones"), [
        ("MAP-2", {"Attic": "MAP-2/30"}, {"Mat": "zid_MAP-2/200"}),
        (None, {"Kitchen": "MAP-1/12", "Attic": "MAP-2/30"},
         {"Rug": "zid_MAP-1/100", "Mat": "zid_MAP-2/200"}),
    ])
    async def test_the_rooms_offered_are_the_ones_the_robot_can_reach(
        self, monkeypatch, on_map, offered, zones,
    ):
        """Two maps, each with a room and a zone: a robot on MAP-2 is
        offered that map's alone, in the room list and as Clean Area
        segments; one that says nothing is offered both (mutmut,
        room_cleaning: the rule could be asked about no robot at all, on
        rooms and on zones, and no test noticed)."""
        from dataclasses import dataclass

        import homeassistant.components.vacuum as vacuum_mod

        from custom_components.roomba_plus.models import ConnectionType, RoombaData
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        @dataclass
        class Segment:  # vacuum.Segment arrives in 2026.3
            id: str
            name: str
            group: str | None = None

        monkeypatch.setattr(vacuum_mod, "Segment", Segment, raising=False)
        meta = {
            "MAP-1": MagicMock(rooms_metadata=[self._room("12", "Kitchen")], zones_metadata=[]),
            "MAP-2": MagicMock(rooms_metadata=[self._room("30", "Attic")], zones_metadata=[]),
        }
        robot = MagicMock()
        robot.get_active_map_versions = AsyncMock(
            return_value=[{"p2map_id": "MAP-1"}, {"p2map_id": "MAP-2"}])
        robot.get_map_metadata = AsyncMock(side_effect=lambda map_id: meta[map_id])
        robot.get_map_region_names = AsyncMock(side_effect=lambda map_id, _version: {
            "MAP-1": {"12": "Kitchen", "100": "Rug"}, "MAP-2": {"30": "Attic", "200": "Mat"},
        }[map_id])
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=robot, prime_rest=robot,
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_status_coordinator=SimpleNamespace(data={"ro-currentstate": {
                "cleanMissionStatus": {"p2mapId": on_map}}} if on_map else {}),
        )
        backend = PrimeRoomCleaning(data, SimpleNamespace(runtime_data=data, options={}))

        assert await backend.available_rooms() == offered
        assert {s.name: s.id for s in await backend.get_segments()} == {
            **{name: f"rid_{room}" for name, room in offered.items()}, **zones}

    @pytest.mark.asyncio
    async def test_the_suction_level_picked_goes_with_the_start(self):
        """4.8-13 (#279): as the app sends it, per region; a level the
        caller gives for a room wins, and a room that only mops gets
        none."""
        from custom_components.roomba_plus.models import ConnectionType, RoombaData
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        robot = SimpleNamespace(send_routine_command_via_cmd_topic=AsyncMock(return_value=True))
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=robot, prime_rest=robot,
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_status_coordinator=SimpleNamespace(data={
                "rw-software": {"lastCommand": {"command": "start", "time": 5}},
            }),
            prime_suction_pick=(2, 5),
        )
        backend = PrimeRoomCleaning(data, SimpleNamespace(runtime_data=data, options={}))

        await backend.clean_rooms(
            ["MAP-1/12", "MAP-1/13", "MAP-1/14"], ordered=False,
            operating_mode=[2, 2, 4], suction_level=[4],
        )

        sent = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        regions = sent["regions"]
        assert [r["params"].get("suctionLevel") for r in regions] == [4, 2, None]
        # F12: the pick at the top of params too, as the app sends its
        # global level beside each room's.
        assert sent["params"] == {"suctionLevel": 2}

    @pytest.mark.asyncio
    async def test_a_start_where_every_room_only_mops_has_no_top_level(self):
        """F12: the app leaves the global level out when no room
        vacuums; the pick then goes nowhere (mutmut, room_cleaning: the
        modes were not handed to the top level and no test noticed)."""
        from custom_components.roomba_plus.models import ConnectionType, RoombaData
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        robot = SimpleNamespace(send_routine_command_via_cmd_topic=AsyncMock(return_value=True))
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=robot, prime_rest=robot,
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_status_coordinator=SimpleNamespace(data={
                "rw-software": {"lastCommand": {"command": "start", "time": 5}},
            }),
            prime_suction_pick=(2, 5),
        )
        backend = PrimeRoomCleaning(data, SimpleNamespace(runtime_data=data, options={}))

        await backend.clean_rooms(["MAP-1/12", "MAP-1/13"], operating_mode=[4, 4])

        sent = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert "suctionLevel" not in sent.get("params", {})
        assert [r["params"].get("suctionLevel") for r in sent["regions"]] == [None, None]

    @pytest.mark.asyncio
    async def test_a_level_for_the_whole_start_is_its_top_level(self):
        """Card I33: `suction_level` on `clean_room` gives every room the
        same level; it goes at the top of the start as the select's pick
        would, and the pick is not touched."""
        from custom_components.roomba_plus.models import ConnectionType, RoombaData
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        robot = SimpleNamespace(send_routine_command_via_cmd_topic=AsyncMock(return_value=True))
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=robot, prime_rest=robot,
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_status_coordinator=SimpleNamespace(data={
                "rw-software": {"lastCommand": {"command": "start", "time": 5}},
            }),
            prime_suction_pick=(2, 5),
        )
        backend = PrimeRoomCleaning(data, SimpleNamespace(runtime_data=data, options={}))

        await backend.clean_rooms(
            ["MAP-1/12", "MAP-1/13"], ordered=False, operating_mode=[2, 2], suction_level=[4, 4],
        )

        sent = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert [r["params"].get("suctionLevel") for r in sent["regions"]] == [4, 4]
        assert sent["params"] == {"suctionLevel": 4}
        assert data.prime_suction_pick == (2, 5)

    @pytest.mark.asyncio
    async def test_without_a_pick_each_room_keeps_its_own_level(self):
        """Review before 4.8.0 (F2): the last start's level is shown, not
        sent; sent, it overrode each room's own level in the app."""
        from custom_components.roomba_plus.models import ConnectionType, RoombaData
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        robot = SimpleNamespace(send_routine_command_via_cmd_topic=AsyncMock(return_value=True))
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=robot, prime_rest=robot,
            connection_type=ConnectionType.CLOUD_ONLY,
            prime_status_coordinator=SimpleNamespace(data={"rw-software": {"lastCommand": {
                "command": "start", "time": 5, "regions": [{"params": {"suctionLevel": 4}}]}}}),
        )
        backend = PrimeRoomCleaning(data, SimpleNamespace(runtime_data=data, options={}))

        await backend.clean_rooms(["MAP-1/12"], ordered=False, operating_mode=[2])

        sent = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert "suctionLevel" not in sent["regions"][0]["params"]
        assert "suctionLevel" not in (sent.get("params") or {})

    @pytest.mark.asyncio
    async def test_room_names_come_back_mapped_to_ids(self):
        backend, _robot = self._backend()

        assert await backend.available_rooms() == {
            "Kitchen": "MAP-1/12", "Living room": "MAP-1/13",
        }

    @pytest.mark.asyncio
    async def test_the_command_carries_an_initiator(self):
        """THE field two field sessions were spent establishing. Without
        it the command is delivered, acknowledged with a PUBACK, and
        silently ignored — the most expensive failure mode available,
        because it looks like success."""
        backend, robot = self._backend()

        await backend.clean_rooms(["12"])

        command = robot.send_routine_command_via_cmd_topic.await_args.args[0]
        assert command.to_json()["initiator"] == "rmtApp"

    @pytest.mark.asyncio
    async def test_a_mode_the_active_fault_rules_out_is_not_sent(self):
        """4.4.2: every Prime region start passes this point. Mopping
        with the pad plate missing (290) is refused; vacuuming is not."""
        backend, robot = self._backend()
        backend._data.hass_ref = None
        backend._data.prime_status_coordinator.data = {
            "ro-currentstate": {"cleanMissionStatus": {"error": 290}},
        }
        with pytest.raises(ServiceValidationError) as err:
            await backend.clean_rooms(["12"], operating_mode=[4])
        assert err.value.translation_key == "prime_start_blocked"
        robot.send_routine_command_via_cmd_topic.assert_not_called()

        await backend.clean_rooms(["12"], operating_mode=[2])
        robot.send_routine_command_via_cmd_topic.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_the_command_uses_start_and_region_id(self):
        """The other half of the finding. `clean` and `id` were an
        assumption in this project's own code until real data settled
        it — a command using them was delivered and did nothing."""
        backend, robot = self._backend()

        await backend.clean_rooms(["12", "13"])

        payload = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert payload["command"] == "start"
        assert [r["region_id"] for r in payload["regions"]] == ["12", "13"]

    @pytest.mark.asyncio
    async def test_two_pass_is_sent_per_room(self):
        """The Classic path has always supported this per room, and the
        confirmed Prime field payload carries twoPass per region too. A
        first draft of the backend interface took only room ids, which
        would have quietly dropped a capability users already have."""
        backend, robot = self._backend()

        await backend.clean_rooms(["12", "13"], two_pass=[True, False])

        regions = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()["regions"]
        assert regions[0]["params"]["twoPass"] is True
        assert regions[1]["params"]["twoPass"] is False

    @pytest.mark.asyncio
    async def test_no_opinion_means_no_params_at_all(self):
        """Omitted rather than sent as False. Sending False would switch
        two-pass OFF for someone who deliberately turned it on -- the
        robot's own setting is the right default, not ours."""
        backend, robot = self._backend()

        await backend.clean_rooms(["12"])

        regions = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()["regions"]
        assert "params" not in regions[0]

    @pytest.mark.asyncio
    async def test_a_short_two_pass_list_leaves_the_rest_alone(self):
        """Callers pass what the user supplied, which may cover fewer
        rooms than were requested. Missing entries must not become
        False."""
        backend, robot = self._backend()

        await backend.clean_rooms(["12", "13"], two_pass=[True])

        regions = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()["regions"]
        assert regions[0]["params"]["twoPass"] is True
        assert "params" not in regions[1]

    @pytest.mark.asyncio
    async def test_suction_level_is_sent_per_room(self):
        """Prime-only: the confirmed field payload carries suctionLevel
        per region, and the Classic room payload has no equivalent.
        Leaving it out would have meant Prime users could not do
        something their own app can."""
        backend, robot = self._backend()

        await backend.clean_rooms(["12", "13"], suction_level=[2, 1])

        regions = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()["regions"]
        assert regions[0]["params"]["suctionLevel"] == 2
        assert regions[1]["params"]["suctionLevel"] == 1

    @pytest.mark.asyncio
    async def test_smart_scrub_is_sent_per_room(self):
        """4.5.0b5, @gunzxz (Plus 405 Combo, cap.scrub 3): accepted and
        dropped before. `swScrub` in the region's params, 1 or 0; a room
        without a value carries none."""
        backend, robot = self._backend()

        await backend.clean_rooms(["12", "13", "14"], smart_scrub=[True, False])

        regions = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()["regions"]
        assert regions[0]["params"] == {"swScrub": 1}
        assert regions[1]["params"] == {"swScrub": 0}
        assert "params" not in regions[2]

    def _wet_backend(self, pp_wet_lvl):
        from custom_components.roomba_plus.models import ConnectionType

        backend, robot = self._backend()
        backend._data.connection_type = ConnectionType.CLOUD_ONLY
        backend._data.prime_status_coordinator.data = {"classic": {"cap": {"ppWetLvl": pp_wet_lvl}}}
        return backend, robot

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("pp_wet_lvl", "key"), [(3, "padPlate"), (2, "reusable")])
    async def test_pad_wetness_goes_out_the_prime_way(self, pp_wet_lvl, key):
        """Card I32 (card#67, @NHastings2): it was taken and dropped. The
        app sends one key, padPlate where ppWetLvl is 3, else reusable,
        at the top and in each region (APK_WISCHNAESSE_RECHERCHE)."""
        backend, robot = self._wet_backend(pp_wet_lvl)

        await backend.clean_rooms(["12", "13"], pad_wetness=[2, 2], operating_mode=[32, 4])

        sent = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert [r["params"]["padWetness"] for r in sent["regions"]] == [{key: 2}, {key: 2}]
        assert sent["params"]["padWetness"] == {key: 2}

    @pytest.mark.asyncio
    async def test_a_room_that_only_vacuums_gets_none(self):
        """One wetness for the whole job, one room vacuumed: the app
        leaves it out there and the job goes ahead."""
        backend, robot = self._wet_backend(3)

        await backend.clean_rooms(["12", "13"], pad_wetness=[3, 3], operating_mode=[2, 32])

        sent = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert "padWetness" not in sent["regions"][0]["params"]
        assert sent["regions"][1]["params"]["padWetness"] == {"padPlate": 3}

    @pytest.mark.asyncio
    async def test_the_select_s_pick_goes_to_the_rooms_that_mop(self):
        """4.9.0b3: the wetness select is a pick sent with the next start,
        as the suction level since #279; a room that only vacuums gets
        none, and the caller's own level wins."""
        backend, robot = self._wet_backend(3)
        backend._data.prime_wetness_pick = (2, None)

        await backend.clean_rooms(["12", "13", "14"], pad_wetness=[3, None, None],
                                  operating_mode=[32, 32, 2])

        sent = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert [r["params"].get("padWetness") for r in sent["regions"]] == [
            {"padPlate": 3}, {"padPlate": 2}, None]
        assert "padWetness" not in sent.get("params", {})

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("pp_wet_lvl", "key"), [(2, "reusable"), (3, "padPlate")])
    async def test_a_pick_alone_takes_the_robot_s_key(self, pp_wet_lvl, key):
        """No wetness from the caller: the pick's key is the robot's,
        `reusable` below a ppWetLvl of 3, `padPlate` at 3 (mutmut,
        room_cleaning: the key was read for no robot, which is
        `reusable`, and only the 2 was tested)."""
        backend, robot = self._wet_backend(pp_wet_lvl)
        backend._data.prime_wetness_pick = (1, None)

        await backend.clean_rooms(["12"], operating_mode=[32])

        sent = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert sent["regions"][0]["params"]["padWetness"] == {key: 1}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("level", [1, 3])
    async def test_the_lowest_and_highest_wetness_go(self, level):
        """Both ends of 1 to 3 are taken (mutmut, room_cleaning: a range
        starting at 2 refused the lightest level and no test noticed)."""
        backend, robot = self._wet_backend(3)

        await backend.clean_rooms(["12"], pad_wetness=[level], operating_mode=[32])

        sent = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert sent["regions"][0]["params"]["padWetness"] == {"padPlate": level}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("pp_wet_lvl", [None, 1, 2])
    async def test_a_pick_that_cannot_go_is_not_refused(self, pp_wet_lvl):
        """Unknown levels, no choice, or a 3 on a robot with two: the
        start goes without it, unlike a level the caller gave."""
        backend, robot = self._wet_backend(pp_wet_lvl)
        backend._data.prime_wetness_pick = (3, None)

        await backend.clean_rooms(["12"], operating_mode=[32])

        sent = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert "padWetness" not in str(sent)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("pp_wet_lvl", "wetness", "modes", "key"), [
        (1, [2], [32], "pad_wetness_not_offered"),
        (None, [2], [32], "pad_wetness_not_known"),   # independent review 8.12., finding 3
        (2, [3], [32], "pad_wetness_out_of_range"),
        (3, [2], [2], "pad_wetness_vacuum_only"),
    ])
    async def test_a_wetness_that_would_do_nothing_is_refused(self, pp_wet_lvl, wetness, modes, key):
        from homeassistant.exceptions import ServiceValidationError

        backend, robot = self._wet_backend(pp_wet_lvl)
        with pytest.raises(ServiceValidationError) as err:
            await backend.clean_rooms(["12"], pad_wetness=wetness, operating_mode=modes)
        assert err.value.translation_key == key
        robot.send_routine_command_via_cmd_topic.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_two_pass_and_suction_level_combine(self):
        """Both are per room and independent; setting one must not
        silently drop the other."""
        backend, robot = self._backend()

        await backend.clean_rooms(["12"], two_pass=[True], suction_level=[2])

        params = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()["regions"][0]["params"]
        assert params["twoPass"] is True
        assert params["suctionLevel"] == 2

    def test_operating_mode_is_offered_now_that_its_values_are_known(self):
        """IT USED TO BE DELIBERATELY OMITTED, and this test used to pin
        that. The reason was honest: "exposing a setting whose valid
        range we cannot determine invites a call that is silently
        rejected, or accepted and wrong."

        The range is determined now -- 2 vacuum, 4 mop, 32 both at once,
        512 vacuum then mop -- confirmed from schedules on two accounts,
        from the app's own operating_mode_defaults, and from a real
        robot's last start command. A user asked for the control
        (@arielgr) and the objection no longer applies.

        The test is kept, inverted: the reversal of a documented
        decision should be as visible as the decision was."""
        import inspect

        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        assert "operating_mode" in inspect.signature(
            PrimeRoomCleaning.clean_rooms
        ).parameters

    @pytest.mark.asyncio
    async def test_ordered_is_passed_through(self):
        """Whether the robot follows the given sequence or picks its own
        route. clean_overdue_rooms sorts by urgency and means it."""
        backend, robot = self._backend()

        await backend.clean_rooms(["12"], ordered=False)

        assert robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()["ordered"] == 0

    @pytest.mark.asyncio
    async def test_room_order_is_preserved(self):
        """clean_overdue_rooms and auto_clean_dirty_rooms sort by
        urgency; a backend that reorders silently discards that."""
        backend, robot = self._backend()

        await backend.clean_rooms(["13", "12"])

        payload = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert [r["region_id"] for r in payload["regions"]] == ["13", "12"]

    @pytest.mark.asyncio
    async def test_a_single_map_needs_no_disambiguation(self):
        """Most accounts. With one map there is nothing to get wrong."""
        backend, robot = self._backend(maps=[{"p2map_id": "ONLY-MAP"}])

        await backend.clean_rooms(["12"])

        payload = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert payload["p2map_id"] == "ONLY-MAP"

    @pytest.mark.asyncio
    async def test_the_robot_own_report_wins_over_list_order(self):
        """MULTI-FLOOR IS REAL: one tester's account holds "1st floor"
        and "2nd floor". The map list has no documented order, so
        picking the first entry is a coin flip performed on someone's
        floor. The robot says where it is; that is the answer."""
        backend, robot = self._backend(
            maps=[{"p2map_id": "FLOOR-1"}, {"p2map_id": "FLOOR-2"}],
            current_map="FLOOR-2",
        )

        await backend.clean_rooms(["12"])

        payload = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert payload["p2map_id"] == "FLOOR-2"

    @pytest.mark.asyncio
    async def test_several_maps_and_no_current_one_refuses(self):
        """Parked, freshly booted, not yet relocalised -- there is no
        honest single answer. Guessing would clean the wrong floor,
        which is obvious to the user and baffling from the logs."""
        from homeassistant.exceptions import HomeAssistantError

        backend, _robot = self._backend(
            maps=[{"p2map_id": "FLOOR-1"}, {"p2map_id": "FLOOR-2"}]
        )

        with pytest.raises(HomeAssistantError, match="2 maps"):
            await backend.clean_rooms(["12"])

    @pytest.mark.asyncio
    async def test_rooms_are_collected_from_every_map(self):
        """A user asking for "Bedroom" should get a match whether or not
        the robot is parked on that floor. Restricting to the current
        map would make one automation work in the evening and fail in
        the morning."""
        backend, robot = self._backend(
            maps=[{"p2map_id": "FLOOR-1"}, {"p2map_id": "FLOOR-2"}]
        )
        first = MagicMock(rooms_metadata=[self._room("12", "Kitchen")])
        second = MagicMock(rooms_metadata=[self._room("20", "Bedroom")])
        robot.get_map_metadata = AsyncMock(side_effect=[first, second])

        assert await backend.available_rooms() == {
            "Kitchen": "FLOOR-1/12", "Bedroom": "FLOOR-2/20",
        }

    @pytest.mark.asyncio
    async def test_map_versions_are_read_as_dicts_not_objects(self):
        """get_active_map_versions() returns plain dicts. Reading them
        with getattr() returns None silently — a mistake made three
        times across these two codebases."""
        backend, _robot = self._backend(maps=[{"p2map_id": "MAP-9"}])

        assert await backend.available_rooms()

    @pytest.mark.asyncio
    async def test_no_map_yields_no_rooms_rather_than_an_error(self):
        """A robot that has not finished mapping yet is a normal state,
        not a fault."""
        backend, _robot = self._backend(maps=[])

        assert await backend.available_rooms() == {}

    @pytest.mark.asyncio
    async def test_cleaning_with_no_maps_at_all_fails_clearly(self):
        """Here an error IS right: the user asked for something specific
        that cannot be done, and silence would look like success."""
        from homeassistant.exceptions import HomeAssistantError

        backend, _robot = self._backend(maps=[])

        with pytest.raises(HomeAssistantError, match="no saved maps"):
            await backend.clean_rooms(["12"])

    @pytest.mark.asyncio
    async def test_a_failing_metadata_call_yields_no_rooms(self):
        """Enrichment, not a hard dependency — a cloud hiccup should not
        take down whatever asked for the room list."""
        backend, robot = self._backend()
        robot.get_map_metadata = AsyncMock(side_effect=RuntimeError("boom"))

        assert await backend.available_rooms() == {}

    @pytest.mark.asyncio
    async def test_rooms_without_a_name_are_skipped(self):
        """An unnamed room cannot be matched against user input, so
        offering it would only produce confusing failures."""
        backend, _robot = self._backend(
            rooms=[self._room("12", "Kitchen"), self._room("13", None)]
        )

        assert await backend.available_rooms() == {"Kitchen": "MAP-1/12"}


class TestRoomNameMatching:
    """Matching typed names against a robot's actual rooms.

    Extracted from the old Classic resolver `_resolve_rooms` (removed in
    4.9, nothing called it) rather than reused: 51 of its 141 lines dealt
    with pmap ids and cross-map conflicts, and it returned
    (region_id, pmap_id) tuples that mean nothing to a Prime robot. The name matching itself is generation-independent, so only
    that part moved.

    The room names below are real ones from field testers' robots."""

    _ROOMS = {"Küche": "12", "Salle à manger": "10", "Salon": "13", "Cellier": "11"}

    def _match(self, requested):
        from custom_components.roomba_plus.room_cleaning import match_room_names

        return match_room_names(self._ROOMS, requested)

    def test_an_exact_name_matches(self):
        assert self._match(["Salon"]) == (["13"], [])


    def test_a_unique_bare_prime_region_id_matches(self):
        """What the map card sends. The Rooms Map publishes each room's
        own id, and xiaomi-vacuum-map-card sends it back on a tap —
        matching only on name and slug meant the card could draw rooms
        and not clean them. @jouwdan (#88)."""
        from custom_components.roomba_plus.room_cleaning import match_room_names

        assert match_room_names({"Study": "MAP-1/16"}, ["16"]) == (["MAP-1/16"], [])

    def test_an_ambiguous_bare_region_id_is_rejected(self):
        """A household with several maps can hold the same bare id twice.
        Picking one would clean a room on the wrong floor, so this
        reports an honest miss — the same rule the name matching
        follows."""
        from custom_components.roomba_plus.room_cleaning import match_room_names

        rooms = {"Downstairs": "MAP-1/16", "Upstairs": "MAP-2/16"}
        assert match_room_names(rooms, ["16"]) == ([], ["16"])

    def test_the_ids_get_schedules_lists(self):
        """Review 4.9.0b1, U1: the card picks a schedule's rooms by these
        ids and cleans them with `clean_room`. Prime lists its rooms by
        that very id; a Classic robot without the map, so there the part
        after it is looked up -- never a room of another floor."""
        from custom_components.roomba_plus.room_cleaning import match_room_names

        prime = {"Downstairs": "MAP-1/16", "Upstairs": "MAP-2/16", "Rug": "MAP-1/zid_3"}
        assert match_room_names(prime, ["MAP-2/16", "MAP-1/zid_3"]) == (["MAP-2/16", "MAP-1/zid_3"], [])
        assert match_room_names(prime, ["MAP-3/16"]) == ([], ["MAP-3/16"])
        classic = {"Kitchen": "12", "Hall": "zid_3"}
        assert match_room_names(classic, ["map1/12", "map1/zid_3"]) == (["12", "zid_3"], [])
        assert match_room_names(classic, ["map1/3"]) == ([], ["map1/3"]), "zone 3 is no room 3"

    def test_a_classic_id_on_the_active_map_beside_another_map(self):
        """Review W5: with a room 12 on two maps the bare 12 is ambiguous,
        and the GET id `A/12` of the active map's room was refused. With
        the active map known it is that room; `B/12` is never it."""
        from custom_components.roomba_plus.room_cleaning import match_room_names

        classic = {"Kitchen": "12", "Bath": "B/12"}
        assert match_room_names(classic, ["A/12", "B/12"], "A") == (["12", "B/12"], [])
        assert match_room_names({"Kitchen": "12"}, ["C/12"], "A") == ([], ["C/12"])
        # The map unknown: the part after it never names another map's room.
        assert match_room_names({"Kitchen": "12", "Bed": "B/7"}, ["C/7"]) == ([], ["C/7"])

    def test_case_does_not_matter(self):
        """Automations and voice assistants are inconsistent about it."""
        assert self._match(["salon"]) == (["13"], [])
        assert self._match(["SALON"]) == (["13"], [])

    def test_accents_can_be_omitted(self):
        """THE reason this logic is worth sharing. Accents are awkward on
        phone keyboards and absent from voice assistants entirely --
        without the slug fallback a German or French user's automation
        fails with 'unknown room' for a room that plainly exists."""
        assert self._match(["kuche"]) == (["12"], [])
        assert self._match(["salle a manger"]) == (["10"], [])
        assert self._match(["salle_a_manger"]) == (["10"], [])

    def test_request_order_is_preserved(self):
        """clean_overdue_rooms sorts by urgency; reordering here would
        silently discard that."""
        assert self._match(["Salon", "Küche", "Cellier"]) == (["13", "12", "11"], [])

    def test_an_unknown_room_is_reported_not_guessed(self):
        """No fuzzy scoring, deliberately: cleaning the wrong room is
        worse than an honest miss, and the user can correct a miss."""
        assert self._match(["Bathroom"]) == ([], ["Bathroom"])

    def test_partial_matches_are_misses(self):
        """"Sal" could be Salon or Salle à manger. Picking one would be
        a coin flip performed on someone's floor."""
        assert self._match(["Sal"]) == ([], ["Sal"])

    def test_a_mixed_request_returns_both_halves(self):
        """The caller needs to know what it can do AND what it cannot,
        so it can act on one and report the other."""
        matched, unmatched = self._match(["Salon", "Bathroom", "kuche"])

        assert matched == ["13", "12"]
        assert unmatched == ["Bathroom"]

    def test_surrounding_whitespace_is_ignored(self):
        """Copy-paste from the iRobot app brings it along."""
        assert self._match(["  Salon  "]) == (["13"], [])

    def test_a_room_requested_twice_is_cleaned_once(self):
        """Sending the same region twice is at best wasted battery."""
        assert self._match(["Salon", "salon"]) == (["13"], [])

    def test_no_rooms_available_means_everything_is_unmatched(self):
        """A robot still mapping has no rooms yet -- the request is not
        wrong, it is just unanswerable right now."""
        from custom_components.roomba_plus.room_cleaning import match_room_names

        assert match_room_names({}, ["Salon"]) == ([], ["Salon"])


class TestCleanRoomUsesTheBackend:
    """The service actually calls the backend it asked for.

    Worth its own tests because the half-finished state was WORSE than
    the original: the gate had been replaced, so a Prime robot passed
    the check, and then the send path still called data.roomba, which is
    None for every Prime entry. The user got through the door and
    crashed behind it.

    The whole suite stayed green throughout, because no test drove a
    Prime robot through this service. That is the same pattern the
    version plan names as the cause of four silent bugs: written,
    unit-tested, never wired up."""

    def _call(self, rooms, *, two_pass=None, ordered=True):
        call = MagicMock()
        # `call.hass` launches the swallow-watch background task, so it
        # needs the helper rather than a bare mock.
        call.hass = hass_mock()
        call.data = {"room_name": rooms}
        if two_pass is not None:
            call.data["two_pass"] = two_pass
        return call

    @pytest.mark.asyncio
    async def test_the_backend_receives_the_resolved_ids(self):
        from custom_components.roomba_plus.services import (
            _async_clean_rooms_via_backend,
        )

        backend = MagicMock()

        # The swallow-watch task is launched through
        # `backend._config_entry.async_create_background_task`, so that
        # entry needs the helper too.
        backend._config_entry = entry_mock()
        backend.available_rooms = AsyncMock(return_value={"Küche": "12", "Salon": "13"})
        backend.clean_rooms = AsyncMock()

        await _async_clean_rooms_via_backend(
            backend, "vacuum.test", ["Salon"], True, [], self._call(["Salon"])
        )

        assert backend.clean_rooms.await_args.args[0] == ["13"]

    @pytest.mark.asyncio
    async def test_the_backend_s_bare_map_decides_a_qualified_id(self):
        """Review W5: the active map's room by its GET id, beside another
        map with the same number."""
        from custom_components.roomba_plus.services import (
            _async_clean_rooms_via_backend,
        )

        backend = MagicMock()
        backend._config_entry = entry_mock()
        backend.bare_map = "A"
        backend.available_rooms = AsyncMock(return_value={"Kitchen": "12", "Bath": "B/12"})
        backend.clean_rooms = AsyncMock()

        await _async_clean_rooms_via_backend(
            backend, "vacuum.test", ["A/12"], True, [], self._call(["A/12"])
        )

        assert backend.clean_rooms.await_args.args[0] == ["12"]

    @pytest.mark.asyncio
    async def test_an_unknown_room_is_refused_before_anything_moves(self):
        """Better a clear error than cleaning some rooms and silently
        skipping others -- the user would not know which."""
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus.services import (
            _async_clean_rooms_via_backend,
        )

        backend = MagicMock()

        backend._config_entry = entry_mock()
        backend.available_rooms = AsyncMock(return_value={"Küche": "12"})
        backend.clean_rooms = AsyncMock()

        with pytest.raises(ServiceValidationError, match="Bathroom"):
            await _async_clean_rooms_via_backend(
                backend, "vacuum.test", ["Bathroom"], True, [], self._call(["Bathroom"])
            )

        backend.clean_rooms.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_error_lists_the_rooms_that_do_exist(self):
        """A user who mistyped needs to see the options, not just be
        told they were wrong."""
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus.services import (
            _async_clean_rooms_via_backend,
        )

        backend = MagicMock()

        backend._config_entry = entry_mock()
        backend.available_rooms = AsyncMock(return_value={"Küche": "12", "Salon": "13"})

        with pytest.raises(ServiceValidationError, match="Küche"):
            await _async_clean_rooms_via_backend(
                backend, "vacuum.test", ["Nope"], True, [], self._call(["Nope"])
            )

    @pytest.mark.asyncio
    async def test_an_explicit_per_room_false_is_not_overridden(self):
        """A first draft used `or` here, so `False or True` silently
        turned a user's explicit "no second pass on this room" into
        yes. This project has repeatedly hit absent-treated-as-false;
        this is the mirror image and just as wrong."""
        from custom_components.roomba_plus.services import (
            _async_clean_rooms_via_backend,
        )

        backend = MagicMock()

        backend._config_entry = entry_mock()
        backend.available_rooms = AsyncMock(return_value={"A": "1", "B": "2"})
        backend.clean_rooms = AsyncMock()

        await _async_clean_rooms_via_backend(
            backend, "vacuum.test", ["A", "B"], True, [False, None],
            self._call(["A", "B"], two_pass=True),
        )

        assert backend.clean_rooms.await_args.kwargs["two_pass"] == [False, True]

    @pytest.mark.asyncio
    async def test_no_rooms_at_all_is_a_clear_error(self):
        """A robot still mapping, or one whose rooms were never named."""
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus.services import (
            _async_clean_rooms_via_backend,
        )

        backend = MagicMock()

        backend._config_entry = entry_mock()
        backend.available_rooms = AsyncMock(return_value={})

        with pytest.raises(ServiceValidationError, match="No rooms with names"):
            await _async_clean_rooms_via_backend(
                backend, "vacuum.test", ["Salon"], True, [], self._call(["Salon"])
            )


class TestPrimeSegmentsForHomeAssistantAreaMapping:
    """Prime's own segment id format, now agreed inside one class.

    Producer and consumer share a prefix that nothing outside these two
    methods would notice drifting apart. They lived in vacuum.py while
    the Classic pair lived here, which split one contract across two
    files -- and briefly across two files in opposite directions, after
    the Classic half moved and the Prime half did not.

    The original bug this covers: a11 advertised CLEAN_AREA to Home
    Assistant and returned no segments for Prime, so the "map segments
    to areas" dialog opened empty. A capability that appears present and
    does nothing is worse than none -- both testers who hit it spent
    their time looking for their own mistake."""

    def _backend(self, rooms):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        backend = PrimeRoomCleaning(MagicMock(blid="BLID"))
        backend.available_rooms = AsyncMock(return_value=rooms)
        backend.clean_rooms = AsyncMock()
        return backend

    @pytest.mark.asyncio
    async def test_room_ids_round_trip_through_the_segment_format(self):
        """The property that matters: whatever get_segments emits,
        clean_segments must decode back to the same room id. If the two
        ever disagree the dialog works and cleaning silently does
        nothing."""
        backend = self._backend({"Salon": "13"})

        await backend.clean_segments([f"{backend._SEGMENT_PREFIX}13"])

        assert backend.clean_rooms.await_args.args[0] == ["13"]

    @pytest.mark.asyncio
    async def test_unrecognised_segment_ids_raise_rather_than_clean_nothing(self):
        """A stale area mapping after a retrain, or segments from a
        different vacuum. Cleaning nothing quietly would look like
        success."""
        from homeassistant.exceptions import ServiceValidationError

        backend = self._backend({"Salon": "13"})

        with pytest.raises(ServiceValidationError):
            await backend.clean_segments(["something_else"])

        backend.clean_rooms.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_segments_are_built_from_the_room_list(self):
        """HA's Segment class arrives in 2026.3 and this environment
        predates it, so get_segments() returns [] here whatever the
        data. What is testable is that it consults the backend at all --
        the original bug was that Prime never got that far."""
        backend = self._backend({"Salon": "13", "Cuisine": "12"})

        await backend.get_segments()

        assert backend.available_rooms.await_count == 1

    def test_both_sides_share_one_prefix_constant(self):
        """Written as a shared constant rather than two literals, so
        producer and consumer cannot drift by a typo."""
        import inspect

        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        produce = inspect.getsource(PrimeRoomCleaning.get_segments)
        consume = inspect.getsource(PrimeRoomCleaning._room_id_for_segment)

        assert "_SEGMENT_PREFIX" in produce
        assert "_SEGMENT_PREFIX" in consume

class TestConsumablePartNaming:
    """Part names come from a table; UNITS come from the server.

    The API identifies consumables by number. A sensor called
    "Consumable - 67" is accurate and useless, so ids map to
    translation keys -- and to keys rather than to a {part} placeholder,
    because a placeholder cannot be translated: "Consommable - Edge
    sweeping brush" looks like a translation that failed halfway.

    UNITS ARE DELIBERATELY NOT IN THAT TABLE. An earlier version put
    them there, inferred by comparing sensor values against app
    screenshots -- 5100 against "85 heures restantes", and so on. The
    inference was correct and hardcoding it was still wrong: a
    diagnostics download then showed the server states count_type per
    part outright. A hardcoded unit disagrees silently the moment a
    robot reports something else."""

    _PARTS = {
        "67": "prime_part_edge_brush",
        "71": "prime_part_multi_surface_brush",
        "72": "prime_part_filter",
        "147": "prime_part_dirt_bag",
        "148": "prime_part_mop_pads",
        # 213 added after @arielgr put the app's maintenance list beside
        # Home Assistant's: four values agreed in sequence -- 14
        # routines, 19, 92 hr, 300 hr -- so the one showing 19 is Cliff
        # Sensors.
        #
        # That method needs two screenshots and settles an id outright.
        # It is how 202 and 212 should be named, if anyone ever finds
        # them in the app at all.
        "213": "prime_part_cliff_sensors",
        # @utkjmitch, by the same method: the app's robot-health screen
        # beside the ids. "Washable mop pad, 8 routines" against 149,
        # "Multi-surface brush, 179 hrs" against 69. 68 is by
        # elimination -- the only remaining part on a robot the app
        # warned needed a new filter -- and he called it the weakest of
        # the three himself.
        #
        # THE SAME THREE PARTS AS 148 / 71 / 72 ABOVE, differently
        # numbered. The part id space is per-SKU, so both sets belong
        # here rather than one replacing the other.
        "68": "prime_part_filter",
        "69": "prime_part_multi_surface_brush",
        "149": "prime_part_mop_pads",
        "202": "prime_part_pad_wash_cleaning",
        "212": "prime_part_pad_wash_replacement",
    }

    def test_the_named_parts_match_the_field_reports(self):
        """SCOPED TO THE NUMERIC IDS, which is what this table records.

        It used to assert equality against the whole of `_KNOWN_PARTS`,
        which was right while that dict held nothing else. App 3.0.0
        added a second vocabulary of speaking `part_id` values
        (`main_brush`, `bag`, `sensor` …), and mapping those broke this
        assertion.

        Narrowed rather than updated: the field reports behind these
        seven are what the test is for, and folding the aliases in would
        mean re-asserting a mapping that has its own test."""
        from custom_components.roomba_plus.sensor_prime import _KNOWN_PARTS

        numeric = {k: v for k, v in _KNOWN_PARTS.items() if k.isdigit()}

        assert numeric == self._PARTS

    def test_no_numeric_id_was_lost_when_the_names_arrived(self):
        """The failure mode a narrowed assertion could hide: an alias
        overwriting a numeric entry, or one quietly disappearing."""
        from custom_components.roomba_plus.sensor_prime import _KNOWN_PARTS

        assert set(self._PARTS) <= set(_KNOWN_PARTS)

    def test_unidentified_parts_stay_numeric(self):
        """202 and 212 both report count_type "pad_washes_used" and
        differ only by category. Two testers looked for them in the app
        and neither found either one -- so they keep their numbers. A
        made-up label gets believed; a bare number invites a question."""
        from custom_components.roomba_plus.sensor_prime import _KNOWN_PARTS

        # 202 and 212 ARE named now -- but for the counter and the
        # action, never for the physical part.
        #
        # The app names two candidate dock components, a "pad washing
        # roller" and a "pad washing basin", and the data does not say
        # which is which: one part with two thresholds and two parts with
        # one each fit equally well. Calling 202 "roller cleaning" would
        # send someone to scrub the wrong component.
        #
        # What IS proven, on two accounts: counter `pad_washes_used`,
        # thresholds 50 and 300, categories maintenance and replacement.
        for key in ("prime_part_pad_wash_cleaning", "prime_part_pad_wash_replacement"):
            assert key in _KNOWN_PARTS.values()

        import json
        from pathlib import Path as _Path

        base = (
            _Path(__file__).resolve().parent.parent
            / "custom_components" / "roomba_plus"
        )
        english = json.loads(
            (base / "translations" / "en.json").read_text(encoding="utf-8")
        )["entity"]["sensor"]

        for key in ("prime_part_pad_wash_cleaning", "prime_part_pad_wash_replacement"):
            label = english[key]["name"].lower()
            assert "roller" not in label, label
            assert "basin" not in label, label

    def test_every_named_part_is_translated_in_every_locale(self):
        """A translation_key with no entry renders as the raw key."""
        import json
        from pathlib import Path

        base = Path(__file__).resolve().parent.parent / "custom_components" / "roomba_plus"
        for locale_file in sorted((base / "translations").glob("*.json")):
            sensors = json.loads(locale_file.read_text(encoding="utf-8"))["entity"]["sensor"]
            missing = [k for k in self._PARTS.values() if k not in sensors]
            assert not missing, f"{locale_file.name}: {missing}"

    def test_names_follow_the_maintenance_prefix_used_by_classic(self):
        """Classic names every consumable "Maintenance - <part>". A
        second vocabulary for the same concept, sitting in the same
        entity list, reads as two integrations rather than one."""
        import json
        from pathlib import Path

        base = Path(__file__).resolve().parent.parent / "custom_components" / "roomba_plus"
        sensors = json.loads(
            (base / "translations" / "en.json").read_text(encoding="utf-8")
        )["entity"]["sensor"]

        classic_prefix = sensors["brush_remaining_hours"]["name"].split("–")[0].strip()
        for key in self._PARTS.values():
            assert sensors[key]["name"].startswith(classic_prefix), key

    def test_minutes_are_shown_as_hours(self):
        """The app displays hours; the wire carries minutes. 5100
        unitless beside an app saying "85 heures" is a wrong number, not
        a labelling quibble."""
        from custom_components.roomba_plus.sensor_prime import _PART_COUNT_UNITS

        assert "minutes" in _PART_COUNT_UNITS

    def test_every_count_type_seen_in_the_field_has_a_unit(self):
        """Verbatim from a real diagnostics download. A missing entry
        means a number with no unit at all."""
        from custom_components.roomba_plus.sensor_prime import _PART_COUNT_UNITS

        for count_type in ("minutes", "evacs", "combo_missions", "pad_washes_used"):
            assert _PART_COUNT_UNITS.get(count_type), count_type

    def test_both_spellings_of_pad_washes_resolve(self):
        """`asset_health_enum` in app 3.0.0 lists `padWashesUsed` AND
        `pad_washes_used` side by side. Only the snake_case form was
        here, so a robot reporting the other showed a bare number.

        Same shape as the `reusablewet`/`reusableWet` bug: one vendor,
        two spellings, and the capture we happened to have carried only
        one of them."""
        from custom_components.roomba_plus.sensor_prime import _PART_COUNT_UNITS

        assert _PART_COUNT_UNITS["padWashesUsed"] == _PART_COUNT_UNITS["pad_washes_used"]


class TestClassicRoomDataDetection:
    """Decides whether a Classic robot is offered room cleaning at all,
    and took three attempts to get right.

    Draft one required `has_cloud` -- too strict. Room names live in
    config_entry.options; the cloud coordinator only ENRICHES them, so
    that locked out every Classic user without credentials. Six existing
    service tests caught it.

    Draft two accepted any SMART robot -- too loose. A smart map with no
    named rooms anywhere has nothing to target, so the service would be
    offered and could only fail. A vacuum test caught that one.

    Neither draft was caught by a test of this function, because it had
    none. Written after a bug hunt found three new functions with zero
    test references between them."""

    def _check(self, *, zone_data=None, coordinator_data=None, has_coordinator=True):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.room_cleaning import _classic_has_room_data

        data = MagicMock(
            cloud_coordinator=MagicMock(data=coordinator_data) if has_coordinator else None
        )
        entry = MagicMock(options={"smart_zone_data": zone_data} if zone_data else {})
        return _classic_has_room_data(data, entry)

    def test_stored_zone_data_alone_is_enough(self):
        """The case draft one broke: a user who named their rooms and
        runs without cloud credentials."""
        assert self._check(zone_data={"1": {"name": "Kitchen"}}, has_coordinator=False)

    def test_cloud_regions_alone_are_enough(self):
        """A user who has never opened the options but whose coordinator
        knows the regions."""
        assert self._check(coordinator_data={"anything": 1})

    def test_neither_source_means_no_room_cleaning(self):
        """The case draft two broke: offering a feature whose every call
        would fail."""
        assert not self._check(has_coordinator=False)

    def test_empty_zone_data_does_not_count(self):
        """The options key exists on every entry once anything has been
        configured. Its presence says nothing; its contents do."""
        assert not self._check(zone_data={}, has_coordinator=False)

    def test_a_coordinator_that_has_not_fetched_yet_does_not_count(self):
        """Early in startup. Answering yes here would offer room
        cleaning for a few seconds and then withdraw it."""
        assert not self._check(coordinator_data=None)


class TestClassicBackendRequiresTheRoomListFirst:
    """`clean_rooms` depends on state that `available_rooms` populates.

    Classic needs each region's pmap_id alongside its id, and that is
    recorded while reading the room list. A backend instance is created
    fresh per request, so calling clean_rooms without having read the
    rooms leaves the index empty.

    This is a genuine ordering dependency between two methods of the
    same object -- exactly the shape that has bitten this project
    before, where step B silently used something step A was supposed to
    have prepared. The difference here is that it fails loudly.

    Worth stating in a test because the interface does not express it:
    nothing in the signature says available_rooms must come first."""

    def _backend(self):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.room_cleaning import ClassicRoomCleaning

        # The client comes off `data`, not from a positional argument --
        # the constructor takes (data, config_entry, hass). Its
        # `send_command` is awaited since roombapy 2.x, so a plain
        # MagicMock fails on the await before the test reaches what it
        # is checking.
        data = MagicMock()
        data.roomba = robot_mock()
        return ClassicRoomCleaning(data, MagicMock(), MagicMock())

    @pytest.mark.asyncio
    async def test_cleaning_without_reading_rooms_first_raises(self):
        """Refusing beats sending. An empty pmap_id produces a command
        the robot accepts and ignores -- the most expensive failure
        available, because it looks like success."""
        from homeassistant.exceptions import HomeAssistantError

        with pytest.raises(HomeAssistantError, match="not been read yet"):
            await self._backend().clean_rooms(["12"])

    @pytest.mark.asyncio
    async def test_reading_rooms_first_makes_cleaning_possible(self):
        """The normal path: both service callers read the room list to
        match names before they can have any ids to clean."""
        from unittest.mock import AsyncMock, MagicMock, patch

        backend = self._backend()
        backend._data.cloud_coordinator = MagicMock(
            data={"x": 1},
            regions=[{"id": "12", "name": "Kitchen", "pmap_id": "MAP-1"}],
            zones=[],
        )
        backend._config_entry.options = {}
        backend._data.roomba_reported_state = MagicMock(return_value={})
        backend._data.has_cloud = True
        backend._hass.async_add_executor_job = AsyncMock()

        rooms = await backend.available_rooms()
        assert rooms == {"Kitchen": "12"}

        with patch.object(backend, "_raise_if_map_updating"):
            await backend.clean_rooms(["12"])

        # The command reaches the robot -- which is the point of the
        # test, and no longer travels through the executor.
        assert backend._data.roomba.send_command.await_count == 1


class TestPrimeMapConsistency:
    """Room ids and the map to clean against come from two independent
    sources, and nothing checked them against each other.

    available_rooms() reads ids per map, from get_map_metadata(). The
    map to send against comes from the robot's own report of where it
    is. Both are correct individually; together they can disagree.

    Found by feeding deliberately inconsistent data rather than by
    reading code -- the pattern-based passes over this file had all come
    back clean."""

    def _backend(self, *, maps, current):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        data = MagicMock(blid="BLID")
        data.prime_rest.get_active_map_versions = AsyncMock(return_value=maps)
        room = MagicMock(room_id="1")
        room.name = "Kitchen"
        data.prime_rest.get_map_metadata = AsyncMock(
            return_value=MagicMock(rooms_metadata=[room])
        )
        data.prime_robot.send_routine_command_via_cmd_topic = AsyncMock()
        data.prime_status_coordinator.data = {
            "ro-currentstate": {"cleanMissionStatus": {"p2mapId": current}}
        }
        return PrimeRoomCleaning(data), data.prime_robot

    def _sent_map(self, robot):
        return robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()["p2map_id"]

    @pytest.mark.asyncio
    async def test_a_map_the_robot_reports_but_does_not_own_is_ignored(self):
        """Carried to another floor, or a map deleted in the app while
        Home Assistant was running. With one map left, its ids are the
        only ids there are, so falling back to it is safe."""
        backend, robot = self._backend(
            maps=[{"p2map_id": "MAP-A"}], current="MAP-GONE"
        )

        await backend.clean_rooms(["1"])

        assert self._sent_map(robot) == "MAP-A"

    @pytest.mark.asyncio
    async def test_an_inconsistent_report_with_several_maps_refuses(self):
        """Here there is no safe fallback: the ids could belong to
        either map, and guessing cleans the wrong floor."""
        from homeassistant.exceptions import HomeAssistantError

        backend, _robot = self._backend(
            maps=[{"p2map_id": "MAP-A"}, {"p2map_id": "MAP-B"}], current="MAP-GONE"
        )

        with pytest.raises(HomeAssistantError, match="2 maps"):
            await backend.clean_rooms(["1"])

    @pytest.mark.asyncio
    async def test_a_consistent_report_is_used_as_before(self):
        """The check must not break the normal multi-floor case it was
        added to protect."""
        backend, robot = self._backend(
            maps=[{"p2map_id": "MAP-A"}, {"p2map_id": "MAP-B"}], current="MAP-B"
        )

        await backend.clean_rooms(["1"])

        assert self._sent_map(robot) == "MAP-B"


class TestRoomIdsAreQualifiedByTheirMap:
    """Room ids are per-map, so two floors both have a room "1".

    THE ROBOT REPORTS NO MAP IN THESE. That is deliberate: they are
    about ids staying distinguishable and payloads carrying the right
    map, not about which rooms get offered. A robot that reports no
    location falls back to offering every map, which is the pre-existing
    behaviour and the case these were written against.

    Which rooms are OFFERED when the robot does report a location is
    covered separately, below.

    Returning bare ids meant "Kitchen" downstairs and "Bedroom"
    upstairs could both resolve to "1", and cleaning targeted whichever
    map the robot happened to be on. Picking Kitchen while the robot
    was upstairs cleaned the bedroom -- silently, because the id was
    perfectly valid on that map too.

    Two testers have multi-floor accounts, so this was reachable rather
    than theoretical.

    Found by feeding two maps with colliding ids. Every pattern-based
    pass over this file had come back clean, because both halves are
    individually correct: listing rooms per map is right, and sending
    against the robot's current map is right. Only together are they
    wrong."""

    def _backend(self, rooms_by_map, maps, current=None):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        def _room(rid, name):
            room = MagicMock(room_id=rid)
            room.name = name
            return room

        data = MagicMock(blid="BLID")
        data.prime_rest.get_active_map_versions = AsyncMock(return_value=maps)

        async def _meta(map_id):
            return MagicMock(
                rooms_metadata=[_room(r, n) for r, n in rooms_by_map.get(map_id, [])]
            )

        data.prime_rest.get_map_metadata = AsyncMock(side_effect=_meta)
        data.prime_robot.send_routine_command_via_cmd_topic = AsyncMock()
        data.prime_status_coordinator.data = (
            {"ro-currentstate": {"cleanMissionStatus": {"p2mapId": current}}}
            if current else {}
        )
        return PrimeRoomCleaning(data), data.prime_robot

    _TWO_FLOORS = {"M1": [("1", "Kitchen")], "M2": [("1", "Bedroom")]}
    _MAPS = [{"p2map_id": "M1"}, {"p2map_id": "M2"}]

    @pytest.mark.asyncio
    async def test_colliding_ids_stay_distinguishable(self):
        """THE bug. Both rooms are id "1" on their own map."""
        backend, _robot = self._backend(self._TWO_FLOORS, self._MAPS, current=None)

        rooms = await backend.available_rooms()

        assert rooms["Kitchen"] != rooms["Bedroom"]

    @pytest.mark.asyncio
    async def test_the_map_comes_from_the_room_not_from_the_robot(self):
        """The command carries the ROOM's map, never the robot's.

        That invariant is unchanged. What changed around it: a room is
        only OFFERED when the robot is on its map, because a robot
        cannot localise against a map it is not standing on -- it
        accepts the start, fails, and sits on the dock with error 224
        (@Thonno, three times, robot never moved).

        So the robot's location decides WHICH rooms appear. Once one
        does, its own map goes in the payload.
        """
        backend, robot = self._backend(self._TWO_FLOORS, self._MAPS, current=None)

        rooms = await backend.available_rooms()
        await backend.clean_rooms([rooms["Kitchen"]])

        payload = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert payload["p2map_id"] == "M1"
        assert payload["regions"][0]["region_id"] == "1"

    @pytest.mark.asyncio
    async def test_rooms_from_two_maps_in_one_call_are_refused(self):
        """One command targets one map. Cleaning half the request and
        silently dropping the rest would be worse than saying so."""
        from homeassistant.exceptions import HomeAssistantError

        backend, _robot = self._backend(self._TWO_FLOORS, self._MAPS, current=None)

        rooms = await backend.available_rooms()

        with pytest.raises(HomeAssistantError, match="different maps"):
            await backend.clean_rooms([rooms["Kitchen"], rooms["Bedroom"]])

    @pytest.mark.asyncio
    async def test_a_single_map_still_works_normally(self):
        """The common case must not pay for the multi-floor fix."""
        backend, robot = self._backend(
            {"ONLY": [("7", "Salon")]}, [{"p2map_id": "ONLY"}]
        )

        rooms = await backend.available_rooms()
        await backend.clean_rooms([rooms["Salon"]])

        payload = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert payload["p2map_id"] == "ONLY"
        assert payload["regions"][0]["region_id"] == "7"


class TestTheMissionPlanReachesTheTimerStore:
    """The link that was missing after the timer store was wired.

    MissionTimerStore was created for Prime and fed phase transitions,
    but nothing called set_mission_plan() -- only the Classic MQTT
    callback path does. Four things silently depended on it:

      - the advance_room service, whose planned_rooms was always empty,
        so it did nothing at all
      - current_room and next_room, both blank
      - the mission progress sensor, showing elapsed time and no
        remaining estimate

    Half working and looking whole, which is the shape this project keeps
    producing: a store created, a store filled, a store read -- each step
    tested fine on its own."""

    def _backend(self):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.mission_timer_store import MissionTimerStore
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        data = MagicMock(blid="BLID")
        data.prime_rest.get_active_map_versions = AsyncMock(
            return_value=[{"p2map_id": "M1"}]
        )
        room = MagicMock(room_id="13")
        room.name = "Salon"
        data.prime_rest.get_map_metadata = AsyncMock(
            return_value=MagicMock(rooms_metadata=[room])
        )
        data.prime_robot.send_routine_command_via_cmd_topic = AsyncMock()
        data.prime_status_coordinator.data = {
            "ro-currentstate": {"cleanMissionStatus": {"p2mapId": "M1"}}
        }
        data.mission_timer_store = MissionTimerStore()
        data.hass_ref = MagicMock()
        entry = MagicMock(entry_id="e1")
        return PrimeRoomCleaning(data, entry, MagicMock()), data.mission_timer_store

    @pytest.mark.asyncio
    async def test_cleaning_records_the_planned_rooms(self):
        from unittest.mock import patch

        backend, store = self._backend()

        with patch.object(backend, "_raise_if_map_updating"):
            await backend.clean_rooms(["M1/13"])

        assert store.planned_rooms == ["13"]

    @pytest.mark.asyncio
    async def test_the_plan_holds_the_rooms_names(self):
        """#259: a plan of ids showed `12` for a room called the office,
        and the timeline, matched by name, never moved it on."""
        from unittest.mock import patch

        backend, store = self._backend()
        backend._data.prime_room_names = {"13": "Salon"}

        with patch.object(backend, "_raise_if_map_updating"):
            await backend.clean_rooms(["M1/13"])

        assert store.planned_rooms == ["Salon"]

    @pytest.mark.asyncio
    async def test_the_current_room_becomes_the_first_one(self):
        """Which is what makes advance_room able to move to a second."""
        from unittest.mock import patch

        backend, store = self._backend()

        with patch.object(backend, "_raise_if_map_updating"):
            await backend.clean_rooms(["M1/13"])

        assert store.current_room == "13"

    @pytest.mark.asyncio
    async def test_no_timer_store_does_not_break_cleaning(self):
        """Recording the plan is enrichment. A Prime entry whose timer
        store failed to load must still be able to clean."""
        from unittest.mock import patch

        backend, _store = self._backend()
        backend._data.mission_timer_store = None

        with patch.object(backend, "_raise_if_map_updating"):
            await backend.clean_rooms(["M1/13"])

        backend._robot.send_routine_command_via_cmd_topic.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_a_read_only_backend_needs_no_context(self):
        """Several call sites build this backend just to list rooms.
        Requiring hass and the config entry would have broken them, which
        is why both are optional."""
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        data = MagicMock(blid="B")
        data.prime_rest.get_active_map_versions = AsyncMock(return_value=[])

        backend = PrimeRoomCleaning(data)

        assert await backend.available_rooms() == {}

    def test_no_time_estimates_are_invented(self):
        """get_time_estimates() would supply them, and its own docstring
        says the request body's key names are unconfirmed. A progress
        sensor that counts rooms without predicting minutes is honest;
        guessing at the body would produce numbers with nothing behind
        them."""
        import inspect

        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        source = inspect.getsource(PrimeRoomCleaning._note_mission_plan)
        # Strip the docstring: it MENTIONS get_time_estimates to explain
        # why it is not used, and asserting on the whole source would
        # therefore fail for the wrong reason. A first version of this
        # test did exactly that.
        code = source.split('"""')[-1]

        assert "get_time_estimates" not in code
        assert "set_mission_plan" in code


class TestTheFactoryNeverReadsHassOffTheConfigEntry:
    """`ConfigEntry` has no `hass` attribute.

    A version of this factory read `config_entry.hass` as a fallback when
    the caller passed no hass. That raises AttributeError on a real
    config entry -- and the factory is called from `supported_features`,
    a property Home Assistant evaluates while registering the entity.

    An exception there means the entity is never added. The vacuum
    entity, the one that shows the robot and starts a clean, vanished for
    a tester on v4.0.0a14 for exactly that reason.

    WHY 4,577 TESTS MISSED IT. Every test passes a MagicMock as the
    config entry, and a MagicMock answers any attribute access with
    another MagicMock. The suite was green against code that raises on
    the first real ConfigEntry it meets.

    That is the general lesson, not a detail: a MagicMock cannot fail an
    attribute the real object does not have."""

    def test_config_entry_really_has_no_hass_attribute(self):
        """The premise. If HA ever adds one, this test says so and the
        rest of this class can be reconsidered."""
        from homeassistant.config_entries import ConfigEntry

        assert not hasattr(ConfigEntry, "hass")

    def test_every_other_config_entry_attribute_this_code_uses_is_real(self):
        """The general form of the bug, checked rather than assumed.

        `config_entry.hass` was the one that bit. This asserts there is
        no second one waiting: every attribute the integration reads off
        a config entry has to be declared on ConfigEntry.

        Worth doing because a MagicMock answers anything, so the test
        suite cannot distinguish a real attribute from an invented one.
        Every access below was green before `hass` was found, and would
        have stayed green with five more like it."""
        import ast
        import inspect
        import re
        from pathlib import Path

        from homeassistant.config_entries import ConfigEntry

        source = inspect.getsource(ConfigEntry)
        declared = set(re.findall(r"^\s{4}(\w+):\s", source, re.M))
        declared |= set(re.findall(r"_setter\(self, [\"'](\w+)[\"']", source))
        declared |= {a for a in dir(ConfigEntry) if not a.startswith("__")}

        root = (
            Path(__file__).resolve().parent.parent
            / "custom_components" / "roomba_plus"
        )
        used: set[str] = set()
        for path in root.glob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Attribute):
                    continue
                value = node.value
                if isinstance(value, ast.Name) and value.id == "config_entry":
                    used.add(node.attr)
                elif isinstance(value, ast.Attribute) and value.attr == "_config_entry":
                    used.add(node.attr)

        unknown = sorted(used - declared)

        assert not unknown, (
            f"read off a config entry but not declared on ConfigEntry: {unknown}"
        )

    def test_the_factory_does_not_reach_for_it(self):
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            async_get_room_cleaning_backend,
        )

        source = inspect.getsource(async_get_room_cleaning_backend)
        code = "\n".join(
            line for line in source.splitlines() if not line.strip().startswith("#")
        )

        assert "config_entry.hass" not in code

    def test_no_module_reads_hass_off_a_config_entry(self):
        """Broader than the factory: the same mistake anywhere else fails
        the same way, and there is no reason to allow it."""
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
            # Strip docstrings as well as comments: several of them
            # explain WHY this attribute must not be used, and a naive
            # text search flags the explanation as the offence.
            docstrings = {
                node.body[0].value.value
                for node in ast.walk(tree)
                if isinstance(
                    node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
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

            assert not re.search(r"config_entry\.hass\b", code), path.name
            # THE SAME MISTAKE SPELLED AS getattr(), which the line above
            # never saw: it returned None quietly in three places, one of
            # them the signal that creates the per-room sensors (@mrsnyds).
            assert not re.search(
                r"getattr\(\s*(config_entry|entry)\s*,\s*[\"']hass[\"']", code
            ), path.name

    def test_a_backend_without_hass_still_works(self):
        """hass is only needed to record the mission plan. Callers that
        have none -- supported_features among them -- must still get a
        working backend, or the capability check turns into a crash."""
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        data = MagicMock(blid="B")
        data.prime_rest.get_active_map_versions = AsyncMock(return_value=[])

        backend = PrimeRoomCleaning(data)

        assert backend is not None


class TestBothZoneKeysCount:
    """Two keys for the same thing, and the check read the wrong one.

    The naming flow writes `smart_zone_labels`. `smart_zone_data` is
    written by exactly one path — the rest980 migration, for people
    arriving from another integration. So a user who named their rooms
    through our own flow still failed this check, and the docstring
    saying "requiring cloud is too strict, room names live in options"
    described a route that did not exist for them.
    """

    def _has_rooms(self, options):
        from types import SimpleNamespace

        from custom_components.roomba_plus.room_cleaning import (
            _classic_has_room_data,
        )

        entry = entry_mock()
        entry.options = options
        data = SimpleNamespace(cloud_coordinator=None)
        return _classic_has_room_data(data, entry)

    def test_the_key_the_naming_flow_writes(self):
        assert self._has_rooms({"smart_zone_labels": {"11": "Kitchen"}}) is True

    def test_the_key_the_migration_writes(self):
        assert self._has_rooms({"smart_zone_data": {"11": {}}}) is True

    def test_neither_and_no_cloud_means_no(self):
        assert self._has_rooms({}) is False

    def test_an_empty_label_map_does_not_count(self):
        """An empty dict is what a config entry looks like before anyone
        has named anything -- it must not read as "rooms available"."""
        assert self._has_rooms({"smart_zone_labels": {}}) is False


class TestAnEmptyMapIdIsRefusedRatherThanSent:
    """@Echovictor37 sent a region command with `map_id=None` on a Combo
    105: the broker returned a PUBACK **and the robot cleaned the whole
    house.** Not the requested room, and not nothing — accepted,
    effective, and not what was asked.

    Our Prime room clean fell through to `""` and sent it. A user asking
    for the kitchen would have got every room, with a success in the log.
    """

    def _source(self):
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
        )

        # The CLASSIC path is the one that fell through. Prime already
        # refused a missing map with a HomeAssistantError -- checked
        # before adding anything, after nearly building the guard twice.
        return inspect.getsource(ClassicRoomCleaning)

    def test_the_empty_case_is_rejected(self):
        source = self._source()

        assert "if not pmap_id:" in source
        assert "ServiceValidationError" in source

    def test_the_message_says_what_would_have_happened(self):
        """"Cannot be sent" is half an answer. Somebody who knows a
        whole-house clean was the alternative can decide whether to start
        one deliberately."""
        source = self._source()
        i = source.index("if not pmap_id:")

        assert "whole-house clean" in source[i:i + 700]

    def test_it_refuses_before_building_the_payload(self):
        """After would be too late: the point is that the payload is
        valid enough to be accepted."""
        source = self._source()

        assert source.index("if not pmap_id:") < source.index("classic_region_start(")


class TestPrimeSendsZonesAsZid:
    """Zones are marked by a `zid_` prefix inside the same region-id
    list as rooms. Classic has split on it since v2.7.0; Prime
    hardcoded RID.

    Found while wiring the clean_zone service for @chairstacker, whose
    robot is Prime — the service would have looked correct and cleaned
    nothing, or the wrong region if a room happened to carry that
    number.
    """

    def test_the_prefix_is_stripped_before_sending(self):
        """The wire carries a bare `100`, not `zid_100` — the prefix is
        our marker, not the robot's."""
        import inspect

        from custom_components.roomba_plus import room_cleaning

        source = inspect.getsource(room_cleaning.PrimeRoomCleaning)

        assert "rid[len(ZID_PREFIX):]" in source

    def test_both_backends_share_one_constant(self):
        """A second literal is how the two would drift apart."""
        from custom_components.roomba_plus.room_cleaning import ZID_PREFIX

        assert ZID_PREFIX == "zid_"

class TestTheMissionPlanGetsBareIds:
    """The mission timer matches planned regions against what the robot
    reports as it cleans, and the robot reports a bare `100`.

    A plan carrying our `zid_` marker would never match, so a zone
    mission would show every region as unvisited for its whole run —
    a failure that looks like the robot ignoring the command.
    """

    def test_the_prefix_is_stripped_for_the_plan(self):
        import inspect

        from custom_components.roomba_plus import room_cleaning

        source = inspect.getsource(room_cleaning.PrimeRoomCleaning)
        after_send = source.split("send_routine_command_via_cmd_topic")[1]

        assert "ZID_PREFIX" in after_send
        assert "_note_mission_plan" in after_send


class TestCleanZoneOnATwoMapRobot:
    """@chairstacker's clean_zone failed on a two-map robot with "not
    currently reporting which map", even mid-mission. _current_map_id
    reads `cleanMissionStatus.p2mapId`, which his robot did not fill --
    but a zone id belongs to exactly one map, and that map was already
    recorded. The command should derive the map from the zone rather
    than refuse.
    """

    @staticmethod
    def _room(room_id, name):
        room = MagicMock(room_id=room_id)
        room.name = name
        return room

    def _backend(self):
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        robot = MagicMock()
        # Two maps, and the robot reports neither as current -- exactly
        # the state that produced the refusal.
        robot.get_active_map_versions = AsyncMock(
            return_value=[{"p2map_id": "MAP-A"}, {"p2map_id": "MAP-B"}]
        )

        # Zone 101 lives on MAP-A, with no name (as @chairstacker's did).
        # get_map_metadata is called per map id; return the right rooms
        # for each.
        map_a = MagicMock()
        map_a.rooms_metadata = [self._room("101", None)]
        map_b = MagicMock()
        map_b.rooms_metadata = [self._room("202", None)]

        async def _metadata(p2map_id):
            return map_a if p2map_id == "MAP-A" else map_b

        robot.get_map_metadata = AsyncMock(side_effect=_metadata)
        robot.send_routine_command_via_cmd_topic = AsyncMock()

        data = MagicMock(blid="BLID123", prime_robot=robot, prime_rest=robot)
        data.prime_status_coordinator.data = {}  # no current map reported
        return PrimeRoomCleaning(data), robot

    @pytest.mark.asyncio
    async def test_zone_command_derives_the_map_from_the_zone(self):
        backend, robot = self._backend()

        # Must NOT raise "not currently reporting which map".
        await backend.clean_rooms(["101"])

        robot.send_routine_command_via_cmd_topic.assert_called_once()
        sent = robot.send_routine_command_via_cmd_topic.call_args
        # The map the zone belongs to, not a guess and not a refusal.
        assert "MAP-A" in str(sent)

    @pytest.mark.asyncio
    async def test_zones_spanning_two_maps_still_refuse(self):
        """Deriving the map only works when the zones agree on one. A
        request mixing maps has no single answer and must still be
        refused rather than silently picking one."""
        from homeassistant.exceptions import HomeAssistantError

        backend, _robot = self._backend()

        with pytest.raises(HomeAssistantError):
            await backend.clean_rooms(["101", "202"])


class TestClassicMopParamsMatchTheCapture:
    """A user asked how to start mopping a Classic robot and could not
    find a way.

    A capture of the iRobot app's own outbound command, posted on
    roomba_rest980's issue tracker, is what makes
    these shapes safe rather than guessed:

        vacuum          operatingMode 2
        vacuum + mop    operatingMode 6, padWetness {disposable, reusable}
        smart scrub     swScrub 1 (the app control was labelled)
        wetness         1 light, 2 standard, 3 hard

    These build the real payload rather than reading the source. Two
    earlier drafts of this class asserted on `inspect.getsource` -- the
    antipattern this project spent a day removing, written by the same
    hand that removed it.
    """

    @staticmethod
    def _params(**kwargs):
        """The `params` a Classic region clean actually sends."""
        import asyncio
        from unittest.mock import AsyncMock, MagicMock, patch

        from custom_components.roomba_plus.room_cleaning import ClassicRoomCleaning

        backend = ClassicRoomCleaning.__new__(ClassicRoomCleaning)
        backend._data = MagicMock()
        backend._data.blid = "BLID1"
        backend._config_entry = MagicMock()
        backend._config_entry.options = {}
        backend._hass = hass_mock()
        backend._roomba = MagicMock()
        backend._pmap_by_region = {"2": "MAP-A"}

        captured = {}

        # CAPTURED AT THE ROBOT, not at the executor. Since roombapy 2.x
        # the command goes straight to `send_command`, so intercepting
        # `async_add_executor_job` would catch nothing and the test would
        # assert against an empty dict.
        async def _send(name, params):
            captured["name"] = name
            captured["params"] = params

        backend._roomba.send_command = _send

        with patch.object(
            ClassicRoomCleaning, "available_rooms", AsyncMock(return_value={"K": "2"})
        ), patch.object(
            ClassicRoomCleaning, "_raise_if_map_updating", MagicMock()
        ), patch.object(
            ClassicRoomCleaning, "_current_pmap_ids",
            MagicMock(return_value=("MAP-A", "V1")), create=True,
        ):
            asyncio.run(backend.clean_rooms(["2"], **kwargs))

        regions = (captured.get("params") or {}).get("regions") or [{}]
        return regions[0].get("params", {})

    def test_pad_wetness_sets_both_pad_types(self):
        """Classic's shape is `{disposable, reusable}`; Prime's is
        `{padPlate}`. Same field name, different structure."""
        params = self._params(pad_wetness=[2])

        assert params["padWetness"] == {"disposable": 2, "reusable": 2}

    def test_smart_scrub_goes_out_as_an_int(self):
        """The wire carries 0/1. `True` is not `1` to a JSON encoder
        that writes `true`."""
        on = self._params(smart_scrub=[True])
        off = self._params(smart_scrub=[False])

        assert on["swScrub"] == 1
        assert off["swScrub"] == 0
        assert not isinstance(on["swScrub"], bool)

    def test_both_are_omitted_when_not_asked_for(self):
        """The pad-wetness selects are device settings. A per-region
        value would silently override what somebody set there."""
        params = self._params()

        assert "padWetness" not in params
        assert "swScrub" not in params


class TestPrimeOffersZonesForAreaMapping:
    """A zone could not be mapped to a Home Assistant area, because it
    was never in the list the mapping dialog shows.

    `get_segments()` built from `available_rooms()`, which reads
    `rooms_metadata` — rooms, not zones. Classic has offered its zones
    all along, in this same file.

    Not a decision: when this was written `available_rooms()` was the
    only name source Prime had. `prime_room_names` came later, for the
    map, and the places already reading the older source were never
    revisited.
    """

    @staticmethod
    def _backend(rooms, names):
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        backend = PrimeRoomCleaning.__new__(PrimeRoomCleaning)
        backend.available_rooms = AsyncMock(return_value=rooms)
        entry = entry_mock()
        entry.runtime_data.prime_room_names = names
        backend._config_entry = entry
        return backend

    @pytest.mark.asyncio
    async def test_a_zone_is_offered(self):
        backend = self._backend(
            rooms={"Kitchen": "10"},
            names={"10": "Kitchen", "107": "Guest Access Zone"},
        )

        segments = await backend.get_segments()
        by_id = {s.id: s for s in segments}

        assert "zid_107" in by_id
        assert by_id["zid_107"].name == "Guest Access Zone"

    @pytest.mark.asyncio
    async def test_a_zone_uses_its_own_prefix(self):
        """`zid_`, not `rid_`: area_resolver distinguishes them, and a
        zone under a room's prefix would collide with a room of the same
        id."""
        backend = self._backend(
            rooms={"Kitchen": "10"}, names={"10": "Kitchen", "10x": "Zone"},
        )

        ids = {s.id for s in await backend.get_segments()}

        assert "rid_10" in ids
        assert "zid_10x" in ids

    @pytest.mark.asyncio
    async def test_rooms_are_not_duplicated_as_zones(self):
        """`prime_room_names` holds both, so a room appearing there must
        not be offered twice."""
        backend = self._backend(
            rooms={"Kitchen": "10"}, names={"10": "Kitchen"},
        )

        segments = await backend.get_segments()

        assert len(segments) == 1

    @pytest.mark.asyncio
    async def test_a_zone_segment_keeps_its_prefix(self):
        """A `zid_` id must reach `clean_rooms` WITH its prefix.

        This asserted the opposite -- that the prefix is stripped, like
        `rid_` -- and shipped in 4.1.0. `_send_region_command()` decides
        between RegionType.ZID and RegionType.RID by looking for exactly
        that prefix, so a stripped zone went out as a room with an id no
        room has: @chairstacker's robot left the dock, localised, found
        nothing and declared the mission complete.

        The old docstring worried that keeping the prefix would "clean
        whatever room shared the remainder". That is the hazard for
        `rid_`, whose remainder is a room id. For `zid_`, stripping is
        what creates the collision.
        """
        from unittest.mock import AsyncMock

        backend = self._backend(rooms={}, names={})
        backend.clean_rooms = AsyncMock()

        await backend.clean_segments(["zid_107"])

        assert backend.clean_rooms.await_args[0][0] == ["zid_107"]

    async def test_a_room_segment_still_loses_its_prefix(self):
        """The negative control: `rid_` must still be stripped, or the
        room id would carry four characters no room id has."""
        from unittest.mock import AsyncMock

        backend = self._backend(rooms={}, names={})
        backend.clean_rooms = AsyncMock()

        await backend.clean_segments(["rid_12"])

        assert backend.clean_rooms.await_args[0][0] == ["12"]


class TestStoredZonesSurviveWithoutCloud:
    """Stored zone data lives in the config entry options and needs no
    cloud. A guard clause discarded it anyway.

    The comment inside this method says a first version "lost every
    user-named room on installs without cloud credentials" and that six
    tests caught it. It came back four lines higher as
    `if coordinator is None: return {}` — and nothing caught it the
    second time, because every test builds a coordinator.

    @Young9898 reported that local-only installs have no way to get
    region ids, and proposed discovering them by launching real
    missions one id at a time. The ids were already there.
    """

    @staticmethod
    def _backend(zone_data, with_cloud):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
        )

        entry = entry_mock()
        entry.options = {"smart_zone_data": zone_data}
        data = MagicMock()
        if with_cloud:
            data.cloud_coordinator.regions = [
                {"id": "10", "name": "Kitchen", "pmap_id": "MAP"}
            ]
            data.cloud_coordinator.zones = []
            # A real coordinator always names its active map; a stored
            # name on another map is qualified with that map (S4).
            data.cloud_coordinator.active_pmap_id = "MAP"
        else:
            data.cloud_coordinator = None
        return ClassicRoomCleaning(data, entry)

    @pytest.mark.asyncio
    async def test_a_local_only_install_still_gets_its_rooms(self):
        """The regression, in one assertion."""
        b = self._backend(
            {"107": {"name": "Guest Zone", "pmap_id": "MAP"}}, with_cloud=False
        )

        rooms = await b.available_rooms()

        assert rooms == {"Guest Zone": "107"}

    @pytest.mark.asyncio
    async def test_cloud_names_still_layer_on_top(self):
        b = self._backend(
            {"107": {"name": "Guest Zone", "pmap_id": "MAP"}}, with_cloud=True
        )

        rooms = await b.available_rooms()

        assert rooms == {"Guest Zone": "107", "Kitchen": "10"}

    @pytest.mark.asyncio
    async def test_nothing_anywhere_is_still_empty(self):
        b = self._backend({}, with_cloud=False)

        assert await b.available_rooms() == {}


class TestAZoneCarriesItsMap:
    """@chairstacker: rooms cleaned, zones failed with "this robot has 2
    maps and is not currently reporting which one it is on".

    `available_rooms()` returns `{p2map_id}/{room_id}`, and
    `clean_rooms()` splits on that slash to learn which map the command
    is for. Zone segment ids had no map in them, so there was nothing to
    split and the two-map branch refused rather than guess. On a
    one-map robot it would have worked by luck.

    The two readers want the parts in opposite orders, which is the
    whole difficulty: `clean_rooms()` wants the map first, and
    `_send_region_command()` looks for `zid_` on what is left after the
    split. So the id is `zid_<map>/<region>` in the UI and
    `<map>/zid_<region>` on the way to the robot.
    """

    @staticmethod
    def _backend():
        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        backend = PrimeRoomCleaning.__new__(PrimeRoomCleaning)
        backend._data = MagicMock()
        backend._data.blid = "BLID1"
        return backend

    async def test_the_map_moves_in_front_of_the_prefix(self) -> None:
        from unittest.mock import AsyncMock

        backend = self._backend()
        backend.clean_rooms = AsyncMock()

        await backend.clean_segments(["zid_MAP-A/107"])

        assert backend.clean_rooms.await_args[0][0] == ["MAP-A/zid_107"]

    async def test_a_room_still_loses_only_its_prefix(self) -> None:
        """The negative control: rooms were never broken and must stay
        exactly as they were."""
        from unittest.mock import AsyncMock

        backend = self._backend()
        backend.clean_rooms = AsyncMock()

        await backend.clean_segments(["rid_MAP-A/12"])

        assert backend.clean_rooms.await_args[0][0] == ["MAP-A/12"]

    async def test_an_unqualified_zone_is_left_alone(self) -> None:
        """Stored zone data predating this has no map in it. Passing it
        through unchanged keeps a one-map robot working rather than
        turning a silent success into a crash."""
        from unittest.mock import AsyncMock

        backend = self._backend()
        backend.clean_rooms = AsyncMock()

        await backend.clean_segments(["zid_107"])

        assert backend.clean_rooms.await_args[0][0] == ["zid_107"]


class TestEveryRoomWasAlsoOfferedAsAZone:
    """@theChef163's zone "Litter" was missing and every room was
    duplicated. One line caused both.

    `available_rooms()` has returned map-qualified ids since 4.1.0 --
    `{p2map_id}/{room_id}` -- but the zone loop's "is this already a
    room?" check inverted that dict and compared its keys against the
    BARE region ids that `prime_room_names` is keyed by. "MAP-A/11"
    never equals "11", so the check never matched and every room was
    emitted a second time under a `zid_` id.

    Invisible in the selector, which keys by name and collapsed each
    pair back to one entry -- which is why it read as "the zone is
    missing" rather than "everything is doubled". Visible in the
    area-mapping dialog, which keys by id: @chairstacker reported
    "they both still have rooms and zones in them", and I read it as a
    description of the grouping rather than the bug it was.

    Reproduced from his diagnostics before being fixed: 21 segments
    where 11 were meant.
    """

    @staticmethod
    def _backend(rooms, names):
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        backend = PrimeRoomCleaning.__new__(PrimeRoomCleaning)
        backend._data = MagicMock()
        backend._data.blid = "BLID1"
        backend.available_rooms = AsyncMock(return_value=rooms)
        backend._named_regions_across_maps = AsyncMock(return_value={})
        backend._region_map_ids = {}
        entry = MagicMock()
        entry.runtime_data.prime_room_names = names
        backend._config_entry = entry
        return backend

    #: His ten rooms and one zone, ids as his diagnostics carry them.
    _ROOMS = {
        "Dining Room": "MAP-A/10", "Living Room": "MAP-A/11",
        "Kitchen": "MAP-A/14", "Laundry": "MAP-A/19",
    }
    _NAMES = {
        "10": "Dining Room", "11": "Living Room",
        "14": "Kitchen", "19": "Laundry", "100": "Litter",
    }

    async def test_a_room_is_not_repeated_as_a_zone(self) -> None:
        backend = self._backend(self._ROOMS, self._NAMES)

        segments = await backend.get_segments()

        rooms = [s for s in segments if s.group == "Room"]
        zones = [s for s in segments if s.group == "Zone"]

        assert len(rooms) == 4
        assert [z.name for z in zones] == ["Litter"]

    async def test_the_zone_is_actually_offered(self) -> None:
        """The half @theChef163 saw: his one zone, absent from a list
        that had ten rooms in it."""
        backend = self._backend(self._ROOMS, self._NAMES)

        segments = await backend.get_segments()

        assert "Litter" in {s.name for s in segments}

    async def test_a_bare_room_id_still_matches(self) -> None:
        """Not every path returns qualified ids -- stored zone data and
        older entries do not. Both spellings have to suppress."""
        backend = self._backend({"Kitchen": "14"}, {"14": "Kitchen"})

        segments = await backend.get_segments()

        assert [s.group for s in segments] == ["Room"]


class TestAdamvigsRoomsAndZones:
    """4.5.4, @adamvig (j7+, one map, 12 rooms, 4 zones): zones 0 and 1
    have no room with the same number and came through as ROOM segments
    too, beside their own zone segments; and the change check never
    matched the list, so "Vacuum segments have changed" kept coming back.
    """

    _MAP = "GcUjbFIeskvUIPeNO"
    _ROOMS = {str(n): f"Room {n}" for n in (4, 5, 7, 8, 9, 11, 13, 14, 15, 16, 17, 18)}
    _ZONES = {"4": "Dining room walkway", "0": "Front Door",
              "5": "Living room rug", "1": "Back Door"}

    def _cloud(self):
        cloud = MagicMock()
        cloud.active_pmap_id = self._MAP
        # regions_by_pmap as it folds them: rooms first, zones fill gaps.
        merged = dict(self._ROOMS)
        for zid, name in self._ZONES.items():
            merged.setdefault(zid, name)
        cloud.regions_by_pmap = {self._MAP: merged}
        cloud.region_names_by_type = {
            self._MAP: {"rid": dict(self._ROOMS), "zid": dict(self._ZONES)},
        }
        cloud.regions = [{"id": k, "name": v} for k, v in self._ROOMS.items()]
        cloud.zones = [
            {"id": k, "name": v, "zone_type": "flooring"} for k, v in self._ZONES.items()
        ]
        return cloud

    def _backend(self):
        from custom_components.roomba_plus.room_cleaning import ClassicRoomCleaning

        backend = ClassicRoomCleaning.__new__(ClassicRoomCleaning)
        data = MagicMock()
        data.blid = "0123456789ABCDEF"
        data.has_cloud = True
        data.cloud_coordinator = self._cloud()
        backend._data = data
        backend._config_entry = MagicMock()
        backend._config_entry.options = {}
        return backend

    async def test_a_zone_is_offered_as_a_zone_only(self) -> None:
        ids = {s.id for s in await self._backend().get_segments()}

        assert f"{self._MAP}_0" not in ids
        assert f"{self._MAP}_1" not in ids
        assert {f"{self._MAP}_zid_{z}" for z in self._ZONES} <= ids
        assert {f"{self._MAP}_{r}" for r in self._ROOMS} <= ids
        assert len(ids) == 16

    async def test_the_check_sees_the_list_home_assistant_shows(self) -> None:
        from custom_components.roomba_plus.room_cleaning import classic_segment_ids

        backend = self._backend()
        shown = {s.id for s in await backend.get_segments()}

        assert classic_segment_ids(backend._data.cloud_coordinator, shown) == shown

    def test_a_mapping_of_another_floor_is_compared_with_that_floor(self) -> None:
        """Which map's rooms are offered follows the robot; a mapping made
        on one floor is not "changed" because the robot went upstairs."""
        from custom_components.roomba_plus.room_cleaning import classic_segment_ids

        cloud = self._cloud()
        cloud.region_names_by_type["UP_MAP"] = {"rid": {"30": "Attic"}, "zid": {}}
        saved = {"UP_MAP_30", *(f"{self._MAP}_zid_{z}" for z in self._ZONES)}

        assert classic_segment_ids(cloud, saved) == saved

    def test_nothing_to_compare_before_the_maps_are_read(self) -> None:
        from custom_components.roomba_plus.room_cleaning import classic_segment_ids

        cloud = self._cloud()
        cloud.active_pmap_id = None
        assert classic_segment_ids(cloud, {"x"}) is None


class TestClassicOffersEveryMapToo:
    """Parity with Prime for Home Assistant's area mapping.

    `clean_rooms()` has resolved the map per region since 4.1.0 --
    "every requested region carries its own map" -- but the segment
    path was left behind. It built every id with the cloud-ACTIVE map's
    prefix and, at clean time, dropped anything not matching it.

    Two consequences. A room on a second floor could not be mapped to an
    area at all. And a mapping that was correct when it was made stopped
    working the moment the cloud's list order moved -- in silence, which
    is the failure this project has spent a week removing.
    """

    @staticmethod
    def _backend(by_map, active="MAP-A"):
        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
        )

        backend = ClassicRoomCleaning.__new__(ClassicRoomCleaning)
        data = MagicMock()
        data.blid = "BLID1"
        data.has_cloud = True
        cloud = MagicMock()
        cloud.active_pmap_id = active
        cloud.regions_by_pmap = by_map
        # The segment list reads rooms from here since 4.5.4, apart from
        # the zones (classic_room_segments).
        cloud.region_names_by_type = {
            pmap_id: {"rid": dict(rooms), "zid": {}} for pmap_id, rooms in by_map.items()
        }
        cloud.regions = [
            {"id": rid, "name": name}
            for rid, name in (by_map.get(active) or {}).items()
        ]
        cloud.zones = []
        data.cloud_coordinator = cloud
        # `_cloud` is a property reading `_data.cloud_coordinator`;
        # setting it directly raises.
        backend._data = data
        backend._config_entry = MagicMock()
        backend._config_entry.options = {}
        # The rest of `clean_segments` needs these; the decode half is
        # what these tests are about.
        backend._roomba = robot_mock()
        backend._pmap_by_region = {}
        backend._hass = MagicMock()
        return backend

    _TWO_MAPS = {
        "MAP-A": {"10": "Kitchen", "11": "Hallway"},
        "MAP-B": {"20": "Master Bathroom", "21": "Hallway"},
    }

    async def test_rooms_from_the_second_map_are_offered(self) -> None:
        backend = self._backend(self._TWO_MAPS)

        names = {s.name for s in await backend.get_segments()}

        assert "Master Bathroom" in names

    async def test_each_id_carries_its_own_map(self) -> None:
        backend = self._backend(self._TWO_MAPS)

        ids = {s.name: s.id for s in await backend.get_segments()}

        assert ids["Master Bathroom"].startswith("MAP-B_")
        assert ids["Kitchen"].startswith("MAP-A_")

    async def test_the_active_map_wins_a_duplicate_name(self) -> None:
        """"Hallway" exists on both floors. The one the robot is on is
        the reading that is right more often -- the same rule
        `available_rooms()` follows."""
        backend = self._backend(self._TWO_MAPS)

        ids = {s.name: s.id for s in await backend.get_segments()}

        assert ids["Hallway"] == "MAP-A_11"

    async def test_a_stored_id_for_another_map_still_cleans(self) -> None:
        """The regression risk: existing area mappings hold ids in this
        exact format. One naming a non-active map was silently dropped;
        it has to reach the robot now, not merely warn.

        Asserts on the command sent: `clean_segments` builds and sends
        the payload itself on Classic rather than delegating to
        `clean_rooms()`, which is a thing worth knowing before writing
        a test against it."""
        backend = self._backend(self._TWO_MAPS)
        backend._raise_if_map_updating = MagicMock()

        await backend.clean_segments(["MAP-B_20"])

        command, params = backend._roomba.send_command.await_args[0]
        assert command == "start"
        assert [r["region_id"] for r in params["regions"]] == ["20"]

    async def test_two_maps_in_one_command_are_refused(self) -> None:
        """The payload carries one pmap_id. Cleaning half of what was
        asked for would be worse than saying no."""
        from unittest.mock import AsyncMock

        from homeassistant.exceptions import ServiceValidationError

        backend = self._backend(self._TWO_MAPS)
        backend.clean_rooms = AsyncMock()
        backend._raise_if_map_updating = MagicMock()

        with pytest.raises(ServiceValidationError):
            await backend.clean_segments(["MAP-A_10", "MAP-B_20"])

        backend._roomba.send_command.assert_not_awaited()

    async def test_a_map_id_containing_underscores_survives(self) -> None:
        """Real p2map ids contain underscores. Splitting on the first
        one would have made "2Bly_kGURy6OcUVTX7FN3w_19" lose its map."""

        backend = self._backend({"2Bly_kGURy6OcUVTX7FN3w": {"19": "Laundry"}},
                                active="2Bly_kGURy6OcUVTX7FN3w")
        backend._raise_if_map_updating = MagicMock()

        await backend.clean_segments(["2Bly_kGURy6OcUVTX7FN3w_19"])

        _command, params = backend._roomba.send_command.await_args[0]
        assert [r["region_id"] for r in params["regions"]] == ["19"]
        assert params["pmap_id"] == "2Bly_kGURy6OcUVTX7FN3w"


class TestBothGenerationsNameTheirMaps:
    """Parity: the selector labels each room with its floor, and a raw
    pmap id means nothing to a person.

    Prime reads the name from `get_active_map_versions()`. Classic has
    it too, but in a different place -- `active_pmapv_details.
    map_header.name`, not at the top of the pmap entry, where there is
    no name at all. Verified against a real /pmaps capture.
    """

    async def test_classic_reads_the_name_from_the_map_header(self) -> None:
        import json
        import pathlib

        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
        )

        pmaps = json.loads(
            (
                pathlib.Path(__file__).parent / "fixtures"
                / "irobot_pmaps_i3plus.json"
            ).read_text(encoding="utf-8")
        )
        backend = ClassicRoomCleaning.__new__(ClassicRoomCleaning)
        data = MagicMock()
        cloud = MagicMock()
        cloud.data = {"pmaps": pmaps}
        data.cloud_coordinator = cloud
        backend._data = data

        assert await backend.map_names() == {"D8MepS5KRD6DTWlG-g5IEw": "Dom"}

    async def test_no_cloud_is_not_an_error(self) -> None:
        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
        )

        backend = ClassicRoomCleaning.__new__(ClassicRoomCleaning)
        data = MagicMock()
        data.cloud_coordinator = None
        backend._data = data

        assert await backend.map_names() == {}

    def test_both_backends_implement_it(self) -> None:
        """The point of the exercise. A method only Prime has is a
        feature only Prime users get."""
        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
            PrimeRoomCleaning,
        )

        assert "map_names" in ClassicRoomCleaning.__dict__
        assert "map_names" in PrimeRoomCleaning.__dict__


class TestARegionIdMeansNothingWithoutItsMap:
    """@ScenicSystemsLLC's Braava ran a favourite against her "Second
    Floor" map while a one-room "master bathroom" map was active. Both
    maps have a region `1`.

    The command was correct -- diagnostics confirm
    `pmap_id: jUdHT1VfTZCaZklWE-_6tw`, regions `["1","5","16","10","18"]`
    -- and the robot cleaned the right five rooms. The DISPLAY said
    "Primary Bathroom" for the whole eighty minutes, because region `1`
    resolved against the active map.

    WORSE THAN THE BUG THIS HELPER WAS WRITTEN FOR. That one produced
    "Room ID 18" -- obviously broken. This produces a real room name
    from a real map, and nothing about it looks wrong.

    Region ids are unique per map, never across maps. The only thing
    that disambiguates them is which map the command named.
    """

    @staticmethod
    def _coordinator():
        cc = MagicMock()
        # Active map: one room, whose id collides with the other map's.
        cc.regions = [{"id": "1", "name": "Primary Bathroom"}]
        cc.zones = []
        cc.regions_by_pmap = {
            "ND9h7_4oR0qDPddhVuW8AQ": {"1": "Primary Bathroom"},
            "jUdHT1VfTZCaZklWE-_6tw": {
                "1": "Master Bedroom", "5": "Bedroom",
                "16": "Bedroom 2", "10": "Guest Bathroom", "18": "Hallway",
            },
        }
        return cc

    def test_without_the_hint_the_active_map_still_wins(self) -> None:
        """Unchanged for every existing caller. The old behaviour is not
        wrong in general -- it is wrong when the command named a
        different map, which the caller has to say."""
        from custom_components.roomba_plus.room_cleaning import (
            region_names_across_maps,
        )

        names = region_names_across_maps(self._coordinator())

        assert names["1"] == "Primary Bathroom"

    def test_the_commanded_map_wins_when_named(self) -> None:
        from custom_components.roomba_plus.room_cleaning import (
            region_names_across_maps,
        )

        names = region_names_across_maps(
            self._coordinator(), "jUdHT1VfTZCaZklWE-_6tw"
        )

        assert names["1"] == "Master Bedroom"

    def test_his_whole_room_list_resolves(self) -> None:
        """All five, in the order the favourite commanded them."""
        from custom_components.roomba_plus.room_cleaning import (
            region_names_across_maps,
        )

        names = region_names_across_maps(
            self._coordinator(), "jUdHT1VfTZCaZklWE-_6tw"
        )
        commanded = ["1", "5", "16", "10", "18"]

        assert [names[r] for r in commanded] == [
            "Master Bedroom", "Bedroom", "Bedroom 2",
            "Guest Bathroom", "Hallway",
        ]

    def test_an_unknown_map_does_not_lose_the_other_names(self) -> None:
        """A stale or misspelled pmap id must not empty the list --
        the hint is a preference, not a filter."""
        from custom_components.roomba_plus.room_cleaning import (
            region_names_across_maps,
        )

        names = region_names_across_maps(self._coordinator(), "no-such-map")

        assert names["1"] == "Primary Bathroom"
        assert names["18"] == "Hallway"


class TestTheRobotSaysWhichRegionsAreZones:
    """@theChef163's "Clean selected room" started a mission that ended
    71 seconds later, `completed`, with zero area cleaned.

    His mission record shows why:

        Region(region_id='100', region_type=RegionType.RID)

    Region 100 is his zone "Litter". His rooms are 10-19; there is no
    room 100. The robot accepted a room id that does not exist, found
    nothing to clean and reported success.

    `rooms_metadata` lists every region on the map -- zones included --
    and each entry carries `region_type`, which the library reads from a
    confirmed live response and maps to `rid` or `zid`. This code
    ignored it and treated every entry as a room.

    Absence still means room: not every capture carries the field, and
    rooms outnumber zones by far.
    """

    @staticmethod
    def _backend(entries):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        backend = PrimeRoomCleaning.__new__(PrimeRoomCleaning)
        backend._data = MagicMock()
        backend._data.blid = "BLID1"
        backend._config_entry = MagicMock()
        backend._config_entry.runtime_data.prime_room_names = {}
        backend._all_map_ids = AsyncMock(return_value=["MAP-A"])
        backend._current_map_id = AsyncMock(return_value="MAP-A")
        backend._map_metadata = AsyncMock(
            return_value=SimpleNamespace(rooms_metadata=entries)
        )
        return backend

    @staticmethod
    def _entry(room_id, name, region_type):
        from types import SimpleNamespace

        return SimpleNamespace(
            room_id=room_id, name=name, region_type=region_type
        )

    #: His map as the cloud reports it.
    def _his_map(self):
        return [
            self._entry("10", "Dining Room", "rid"),
            self._entry("14", "Kitchen", "rid"),
            self._entry("19", "Laundry", "rid"),
            self._entry("100", "Litter", "zid"),
        ]

    async def test_a_zone_is_offered_but_never_as_a_room_id(self) -> None:
        """The fault was the missing TYPE, not the zone being offered.

        His "Litter" went out as a room id, the robot found no such
        room, and the mission ended after 71 seconds having cleaned
        nothing. Excluding zones fixed the symptom; carrying the `zid_`
        prefix fixes the cause -- `_send_region_command()` types
        anything with that prefix as `RegionType.ZID`.

        So the zone is reachable by name now, and still cannot be sent
        as a room.
        """
        backend = self._backend(self._his_map())

        rooms = await backend.available_rooms()

        assert set(rooms) == {"Dining Room", "Kitchen", "Laundry", "Litter"}
        assert rooms["Litter"].split("/", 1)[1].startswith("zid_")
        for name in ("Dining Room", "Kitchen", "Laundry"):
            assert not rooms[name].split("/", 1)[1].startswith("zid_"), name

    async def test_the_zone_is_recorded_rather_than_dropped(self) -> None:
        """It still has to reach the user -- under the zone prefix, so
        the command goes out as `zid`."""
        backend = self._backend(self._his_map())

        await backend.available_rooms()

        assert backend._zone_region_ids == {"100"}

    async def test_a_missing_region_type_still_means_room(self) -> None:
        """Older captures carry no such field. Treating absence as
        "zone" would empty the room list on every one of them."""
        backend = self._backend([self._entry("10", "Dining Room", None)])

        rooms = await backend.available_rooms()

        assert "Dining Room" in rooms
        assert backend._zone_region_ids == set()

    async def test_the_enum_form_is_accepted_too(self) -> None:
        """The library maps the wire value to a `RegionType`; a plain
        string arrives from older or hand-built data."""
        from roombapy_prime.models import RegionType

        backend = self._backend([self._entry("100", "Litter", RegionType.ZID)])

        rooms = await backend.available_rooms()

        # Recognised as a zone whichever form it arrives in: offered by
        # name, and carrying the prefix that types it on the wire.
        assert rooms["Litter"].endswith("/zid_100")
        assert backend._zone_region_ids == {"100"}


class TestAZoneReachesTheRobotAsAZone:
    """End to end for @theChef163's case: the zone has to survive from
    the segment list to the wire.

    Before the `region_type` fix his zone was offered as a ROOM, so the
    command went out as `RegionType.RID` with region 100 -- an id no
    room on his map has. The robot accepted it, found nothing and
    reported `completed` in 71 seconds.
    """

    @staticmethod
    def _backend():
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        backend = PrimeRoomCleaning.__new__(PrimeRoomCleaning)
        backend._data = MagicMock()
        backend._data.blid = "BLID1"
        backend._raise_if_map_updating = MagicMock()
        backend._send_region_command = AsyncMock()
        backend._current_map_id = AsyncMock(return_value="MAP-A")
        backend._all_map_ids = AsyncMock(return_value=["MAP-A"])
        backend._region_to_map = AsyncMock(return_value={})
        backend._note_mission_plan = MagicMock()
        return backend

    async def test_the_prefix_survives_to_the_send(self) -> None:
        """`_send_region_command()` picks RID or ZID from this prefix.
        Strip it anywhere earlier and the zone goes out as a room."""
        backend = self._backend()

        await backend.clean_segments(["zid_100"])

        _map, region_ids = backend._send_region_command.await_args[0][:2]
        assert region_ids == ["zid_100"]

    async def test_a_room_still_arrives_bare(self) -> None:
        """The other half: a room must NOT gain a zone prefix."""
        backend = self._backend()

        await backend.clean_segments(["rid_MAP-A/14"])

        _map, region_ids = backend._send_region_command.await_args[0][:2]
        assert region_ids == ["14"]

class TestAZoneKnowsItsMapEvenWhenTheRobotDoesNot:
    """@chairstacker's robot has two maps and does not populate
    `cleanMissionStatus.p2mapId`. Cleaning a zone failed with:

        This robot has 2 maps and is not currently reporting which one
        it is on, so there is no way to tell which floor's rooms you
        mean.

    The map was knowable the whole time. `_region_to_map()` reads
    `rooms_metadata`, which lists every region including zones, and is
    keyed by BARE region id. A zone arrives as `zid_100`, so the lookup
    missed and the map stayed unknown.

    Invisible on a one-map robot -- the fallback picks the only map.
    Fatal on two.
    """

    @staticmethod
    def _backend(region_to_map, map_ids):
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        backend = PrimeRoomCleaning.__new__(PrimeRoomCleaning)
        backend._data = MagicMock()
        backend._data.blid = "BLID1"
        backend._raise_if_map_updating = MagicMock()
        backend._send_region_command = AsyncMock()
        backend._note_mission_plan = MagicMock()
        backend._current_map_id = AsyncMock(return_value=None)
        backend._all_map_ids = AsyncMock(return_value=map_ids)
        backend._region_to_map = AsyncMock(return_value=region_to_map)
        return backend

    async def test_a_zone_resolves_its_map_on_a_two_map_robot(self) -> None:
        backend = self._backend({"100": "UPSTAIRS", "11": "DOWN"},
                                ["DOWN", "UPSTAIRS"])

        await backend.clean_segments(["zid_100"])

        p2map_id = backend._send_region_command.await_args[0][0]
        assert p2map_id == "UPSTAIRS"

    async def test_the_prefix_still_reaches_the_send(self) -> None:
        """Resolving the map must not consume the prefix -- the send
        decides room-versus-zone from it."""
        backend = self._backend({"100": "UPSTAIRS"}, ["DOWN", "UPSTAIRS"])

        await backend.clean_segments(["zid_100"])

        region_ids = backend._send_region_command.await_args[0][1]
        assert region_ids == ["zid_100"]

    async def test_an_unknown_zone_still_refuses_honestly(self) -> None:
        """If the id is on no map we know of, guessing between two is
        worse than refusing. That guard stays."""
        from homeassistant.exceptions import HomeAssistantError

        backend = self._backend({"11": "DOWN"}, ["DOWN", "UPSTAIRS"])

        with pytest.raises(HomeAssistantError):
            await backend.clean_segments(["zid_999"])

    async def test_one_map_was_never_affected(self) -> None:
        """Why this went unnoticed: with a single map the fallback picks
        it regardless of whether the lookup matched."""
        backend = self._backend({}, ["ONLY"])

        await backend.clean_segments(["zid_100"])

        assert backend._send_region_command.await_args[0][0] == "ONLY"


class TestTheServiceKnowsTheRoomsTheDisplayShows:
    """@mnsnyds passed "Guest Bath" and "Dining Room" to `clean_room`.
    Both are real rooms on his robot -- they appear in his room names,
    in the selector and in the display. The service answered:

        Unknown room(s) for vacuum.ronald_roomba:
        ['Guest Bath', 'Dining Room']

    The name matcher handles both fine, including whitespace and case.
    What was empty was the LIST it matched against.

    TWO SOURCES FOR THE SAME NAMES. The display and the selector read
    `prime_room_names`; `available_rooms()` read only `rooms_metadata`.
    When map metadata is empty -- not fetched, or a failed fetch -- the
    service sees no rooms at all while the names sit visible beside it.
    """

    #: His nine rooms, from his own diagnostics.
    HIS_ROOMS = {
        "10": "Great Room", "11": "Master Bedroom", "17": "Kitchen",
        "18": "Dining Room", "13": "Guest Room", "12": "Master Bath",
        "14": "Hallway", "16": "Master Closet", "15": "Guest Bath",
    }

    def _backend(self, map_ids, names=None):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        backend = PrimeRoomCleaning.__new__(PrimeRoomCleaning)
        backend._data = MagicMock()
        backend._data.blid = "BLID1"
        entry = MagicMock()
        entry.runtime_data.prime_room_names = (
            self.HIS_ROOMS if names is None else names
        )
        backend._config_entry = entry
        backend._all_map_ids = AsyncMock(return_value=map_ids)
        backend._current_map_id = AsyncMock(
            return_value=map_ids[0] if map_ids else None
        )
        backend._map_metadata = AsyncMock(
            return_value=SimpleNamespace(rooms_metadata=[])
        )
        return backend

    async def test_his_request_resolves(self) -> None:
        from custom_components.roomba_plus.room_cleaning import (
            match_room_names,
        )

        available = await self._backend(["MAP-A"]).available_rooms()
        room_ids, unknown = match_room_names(
            available, ["Guest Bath", "Dining Room"]
        )

        assert unknown == []
        assert room_ids == ["MAP-A/15", "MAP-A/18"]

    async def test_every_named_room_comes_through(self) -> None:
        available = await self._backend(["MAP-A"]).available_rooms()

        assert len(available) == len(self.HIS_ROOMS)

    async def test_two_maps_still_refuse(self) -> None:
        """`prime_room_names` is merged across maps and carries no map of
        its own. Qualifying an id on a two-map robot would be guessing a
        floor -- refusing is the honest answer."""
        available = await self._backend(["MAP-A", "MAP-B"]).available_rooms()

        assert available == {}

    async def test_metadata_wins_when_it_has_anything(self) -> None:
        """The fallback is last-resort. Real metadata carries per-map,
        user-set names and must not be displaced by the merged cache."""
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        backend = self._backend(["MAP-A"])
        backend._map_metadata = AsyncMock(
            return_value=SimpleNamespace(
                rooms_metadata=[
                    SimpleNamespace(
                        room_id="10", name="Renamed Room", region_type="rid"
                    )
                ]
            )
        )

        available = await backend.available_rooms()

        assert available == {"Renamed Room": "MAP-A/10"}

    async def test_no_names_cached_is_not_an_error(self) -> None:
        backend = self._backend(["MAP-A"], names=None if False else {})

        assert await backend.available_rooms() == {}


class TestTheNameFallbackDoesNotUndoTheZoneFix:
    """The cached-name fallback added for @mrsnyds nearly reintroduced
    @theChef163's bug one release later.

    `prime_room_names` is a flat id-to-name map with NO region types in
    it. Building rooms from it offers every region as a room -- zones
    included -- which is exactly the fault that made his "Clean selected
    room" start a mission that ended in 71 seconds with nothing cleaned.

    `discovered_zone_ids` on the config entry is the only zone knowledge
    available when map metadata is not.
    """

    def _backend(self, names, zone_ids=()):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        backend = PrimeRoomCleaning.__new__(PrimeRoomCleaning)
        backend._data = MagicMock()
        backend._data.blid = "BLID1"
        entry = MagicMock()
        entry.runtime_data.prime_room_names = names
        entry.options = {"discovered_zone_ids": list(zone_ids)}
        backend._config_entry = entry
        backend._all_map_ids = AsyncMock(return_value=["MAP-A"])
        backend._current_map_id = AsyncMock(return_value="MAP-A")
        backend._map_metadata = AsyncMock(
            return_value=SimpleNamespace(rooms_metadata=[])
        )
        return backend

    async def test_a_known_zone_carries_the_zone_prefix(self) -> None:
        """His layout: 100 is the zone "Litter", 10-19 are rooms.

        The cache has no region types, so `discovered_zone_ids` is the
        only thing that can tell them apart on this path. It still has
        to, because an untyped zone id is what made his mission finish
        in 71 seconds having cleaned nothing.
        """
        backend = self._backend(
            {"100": "Litter", "10": "Dining Room", "14": "Kitchen"},
            zone_ids=["100"],
        )

        rooms = await backend.available_rooms()

        assert sorted(rooms) == ["Dining Room", "Kitchen", "Litter"]
        assert rooms["Litter"].endswith("/zid_100")
        assert rooms["Kitchen"].endswith("/14")

    async def test_the_rooms_still_come_through(self) -> None:
        backend = self._backend({"15": "Guest Bath", "18": "Dining Room"})

        rooms = await backend.available_rooms()

        assert sorted(rooms) == ["Dining Room", "Guest Bath"]

    async def test_the_ids_carry_their_map(self) -> None:
        """Qualified, so `clean_rooms()` takes the explicit-map path and
        never needs the region-to-map lookup -- which reads the same
        empty metadata and would have failed the same way."""
        backend = self._backend({"15": "Guest Bath"})

        rooms = await backend.available_rooms()

        assert rooms["Guest Bath"] == "MAP-A/15"

    async def test_the_map_lookup_is_not_consulted(self) -> None:
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.room_cleaning import (
            match_room_names,
        )

        backend = self._backend({"15": "Guest Bath", "18": "Dining Room"})
        backend._raise_if_map_updating = MagicMock()
        backend._send_region_command = AsyncMock()
        backend._note_mission_plan = MagicMock()
        backend._region_to_map = AsyncMock(
            side_effect=AssertionError("should not be needed")
        )

        available = await backend.available_rooms()
        room_ids, _ = match_room_names(
            available, ["Guest Bath", "Dining Room"]
        )
        await backend.clean_rooms(room_ids)

        p2map_id, regions = backend._send_region_command.await_args[0][:2]
        assert p2map_id == "MAP-A"
        assert regions == ["15", "18"]


class TestClassicKnowsWhichFloorItIsOn:
    """A Classic robot reports no `p2mapId` -- that is Prime's field --
    so `where_the_robot_is()` returned nothing for it, and the wrong-floor
    warning could never fire on the generation that needed it most.

    IT DOES NOT NEED TO REPORT ONE. `lastCommand.pmap_id` names the map
    the robot was last sent to, and a robot that finished a mission on a
    floor is standing on that floor: it drove back to the dock there.

    NOT `active_pmap_id`, which is the cloud's most-recently-updated map.
    @ScenicSystemsLLC checked directly -- two missions against one map,
    forced fresh reads, and the active map never moved off the other.
    On his Braava and on @Thonno's i7+ the two disagree, and
    `lastCommand` is the one that tracks reality.

    @Thonno's start failed with "Smart Map localization failed" because
    the robot was on the floor `lastCommand` names. Nothing in the log
    connected the error to the floor.
    """

    @staticmethod
    def _backend(last_command):
        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
        )

        backend = ClassicRoomCleaning.__new__(ClassicRoomCleaning)
        backend._data = MagicMock()
        backend._data.blid = "BLID1"
        backend._data.roomba_reported_state = MagicMock(
            return_value={"lastCommand": last_command}
        )
        return backend

    async def test_the_last_commanded_map_is_the_remembered_floor(self) -> None:
        """His real values: the command named one map, the cloud another."""
        backend = self._backend({"pmap_id": "oGwE49YGTeWffssbEVx65g"})

        on_map, is_live = await backend.where_the_robot_is()

        assert on_map == "oGwE49YGTeWffssbEVx65g"

    async def test_it_is_never_reported_as_live(self) -> None:
        """A memory, not a measurement. It is right until somebody
        carries the robot upstairs, and a consumer has to be able to
        tell the difference."""
        backend = self._backend({"pmap_id": "MAP-A"})

        _on_map, is_live = await backend.where_the_robot_is()

        assert is_live is False

    async def test_no_last_command_means_no_claim(self) -> None:
        """A robot that has never been sent anywhere has no floor, and
        guessing one would be worse than admitting it."""
        for empty in ({}, {"pmap_id": None}, {"pmap_id": ""}):
            backend = self._backend(empty)

            assert await backend.where_the_robot_is() == (None, False)

    def test_the_warning_reaches_the_classic_path(self) -> None:
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
        )

        source = inspect.getsource(ClassicRoomCleaning.clean_rooms)

        assert "where_the_robot_is()" in source
        assert "Sending anyway" in source

    def test_the_warning_does_not_block(self) -> None:
        """Somebody may have carried the robot. Refusing would turn a
        hint into an obstacle."""
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
        )

        source = inspect.getsource(ClassicRoomCleaning.clean_rooms)
        # From the CALL, not the comment that mentions it first.
        block = source[source.index("await self.where_the_robot_is()"):]

        assert "_LOGGER.warning" in block[:600]
        assert "raise" not in block[:600]


class TestTheFourCommandPathsStayInStep:
    """There are four ways to tell a robot to clean a region, and they
    grew from two directions: the segment pair from Home Assistant's
    vacuum platform, the room pair from this project's own service.

    The name-resolution difference between them is real -- one takes a
    selection, the other takes typed text. Everything else is the same
    question asked four times: which map, is it a zone, is the robot
    even on that floor.

    Nothing kept the answers in step, and they drifted. The wrong-floor
    warning reached two paths, then a third, and was missing from the
    fourth until somebody asked. `clean_zone` carried the mirror of a
    fault fixed in `clean_room` for a release.

    `scripts/check_command_path_parity.py` asks the question once. This
    pins that it exists, runs, and is wired in -- a guard nobody runs is
    not a guard.
    """

    def test_the_guard_passes_on_the_current_tree(self) -> None:
        import subprocess
        import sys

        result = subprocess.run(
            [sys.executable, "scripts/check_command_path_parity.py"],
            capture_output=True,
            text=True,
            check=False,
        )

        assert result.returncode == 0, result.stdout + result.stderr

    def test_every_accepted_absence_carries_a_reason(self) -> None:
        """An empty reason would make the entry a silencer rather than a
        record."""
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "_parity", "scripts/check_command_path_parity.py"
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        assert mod.ACCEPTED
        for (concern, path), reason in mod.ACCEPTED.items():
            assert reason.strip(), f"{concern} / {path}"
            assert len(reason) > 20, f"{concern} / {path}: {reason!r}"

    def test_it_runs_in_ci(self) -> None:
        import pathlib

        workflow = pathlib.Path(".github/workflows/validate.yml").read_text(
            encoding="utf-8"
        )

        assert "check_command_path_parity.py" in workflow


class TestTheServiceRemembersWhatTheButtonRemembers:
    """@mrsnyds' button has worked since 4.1.3. His `clean_room` call
    with the same rooms has never worked. Same robot, same rooms, same
    moment.

    THE DIFFERENCE WAS A MEMORY. The selector calls `get_segments()`,
    and on failure returns early -- leaving its previous `{name: id}`
    map in place. The button then cleans from the last list that
    resolved, and the user sees the rooms in the dropdown the whole
    time.

    `available_rooms()` asked live every time. When the lookup yielded
    nothing it returned nothing, and the service told him his rooms were
    unknown while the same rooms sat in the dropdown beside it.

    A slightly stale list beats "your rooms do not exist" -- which is
    the selector's judgement already. This only makes the service share
    it.
    """

    @staticmethod
    def _backend(map_ids, metadata_rooms):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        backend = PrimeRoomCleaning.__new__(PrimeRoomCleaning)
        backend._data = MagicMock()
        backend._data.blid = "BLID1"
        entry = MagicMock()
        entry.runtime_data.prime_room_names = {}
        entry.options = {}
        backend._config_entry = entry
        backend._current_map_id = AsyncMock(return_value="MAP-A")
        backend._all_map_ids = AsyncMock(return_value=map_ids)
        backend._map_metadata = AsyncMock(
            return_value=SimpleNamespace(rooms_metadata=metadata_rooms)
        )
        return backend

    @staticmethod
    def _room(room_id, name):
        from types import SimpleNamespace

        return SimpleNamespace(room_id=room_id, name=name, region_type="rid")

    async def test_his_rooms_survive_a_failed_lookup(self) -> None:
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus.room_cleaning import (
            match_room_names,
        )

        backend = self._backend(
            ["MAP-A"],
            [self._room("15", "Guest Bath"), self._room("18", "Dining Room")],
        )
        assert await backend.available_rooms()

        # The maps go away, which is the state his diagnostics show.
        backend._all_map_ids = AsyncMock(return_value=[])

        available = await backend.available_rooms()
        room_ids, unknown = match_room_names(
            available, ["Guest Bath", "Dining Room"]
        )

        assert unknown == []
        assert room_ids == ["MAP-A/15", "MAP-A/18"]

    async def test_a_fresh_result_replaces_the_memory(self) -> None:
        """Otherwise a renamed or deleted room would live forever."""
        from unittest.mock import AsyncMock
        from types import SimpleNamespace

        backend = self._backend(["MAP-A"], [self._room("15", "Guest Bath")])
        await backend.available_rooms()

        backend._map_metadata = AsyncMock(
            return_value=SimpleNamespace(
                rooms_metadata=[self._room("15", "Powder Room")]
            )
        )

        assert sorted(await backend.available_rooms()) == ["Powder Room"]

    async def test_nothing_remembered_is_still_nothing(self) -> None:
        """A robot that has never resolved a room must not appear to
        have some."""
        backend = self._backend([], [])

        assert await backend.available_rooms() == {}


class TestTheMapAndItsVersionTravelTogether:
    """A command carries a map id and that map's version id. Sending one
    map's id with another map's version asks the robot to localise
    against a pairing that does not exist, and it answers with error
    224, "Smart Map localization failed".

    @Thonno hit it on a two-map i7+ standing on its own dock, having
    moved nothing. It happened whenever he cleaned rooms on the map the
    cloud did not call active -- which on a two-map robot is half the
    time.

    TWO PATHS, TWO SHAPES OF THE SAME FAULT:

      - `clean_rooms` resolved the map per region correctly and then
        attached `active_user_pmapv_id` regardless
      - `clean_segments` grouped segments by their own map and then put
        `active_pmap_id` in the payload, so map A's id went out with map
        B's regions

    Invisible on a one-map robot, where active and requested are always
    the same map. That is most robots, which is why it survived.
    """

    def test_clean_rooms_asks_for_the_version_of_its_own_map(self) -> None:
        """Classic's `clean_rooms` -- Prime resolves its version through
        a different path. Since 4.2.13 the cloud is asked for the map
        being cleaned, whichever it is (resolve_user_pmapv_id), rather
        than for the active map's version behind a map check."""
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
        )

        source = inspect.getsource(ClassicRoomCleaning.clean_rooms)
        call = source[source.index("resolve_user_pmapv_id("):]
        call = call[: call.index(")\n")]

        assert call.rstrip().endswith("pmap_id,"), call
        assert "active_user_pmapv_id" not in source

    @pytest.mark.asyncio
    async def test_clean_segments_sends_the_segments_own_map_and_its_version(self, hass) -> None:
        """A segment of the other map goes out with that map's id and that
        map's version, not the active map's (@Thonno, error 224)."""
        from tests.command_matrix import MAP_B, VERSION_B, classic_entry

        entry, roomba = classic_entry(hass)
        backend = rc.ClassicRoomCleaning(entry.runtime_data, entry, hass)

        await backend.clean_segments([f"{MAP_B}_9"])

        _cmd, params = roomba.send_command.await_args.args
        assert params["pmap_id"] == MAP_B
        assert params["user_pmapv_id"] == VERSION_B

    def test_each_map_gets_its_own_version_from_the_cloud(self) -> None:
        """The behaviour the two source checks above stand for: on a
        two-map account, each map is paired with its own version, and
        neither with the other's."""
        from custom_components.roomba_plus.room_cleaning import (
            resolve_user_pmapv_id,
        )

        cloud = {"pmaps": [
            {"active_pmapv_details": {"active_pmapv": {"pmap_id": "A", "pmapv_id": "vA"}}},
            {"active_pmapv_details": {"active_pmapv": {"pmap_id": "B", "pmapv_id": "vB"}}},
        ]}
        state = {"pmaps": [{"A": "liveA"}, {"B": "liveB"}]}

        assert resolve_user_pmapv_id(state, cloud, "A") == "vA"
        assert resolve_user_pmapv_id(state, cloud, "B") == "vB"

    def test_neither_path_pairs_a_map_with_another_maps_version(self) -> None:
        """The shape to keep out, in either method: reaching for the
        active map's version or id without first establishing that the
        active map is the one being cleaned."""
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
        )

        for method in (
            ClassicRoomCleaning.clean_rooms,
            ClassicRoomCleaning.clean_segments,
        ):
            source = inspect.getsource(method)
            lines = [
                l for l in source.splitlines()
                if not l.strip().startswith("#")
            ]
            for line_no, line in enumerate(lines):
                if "active_user_pmapv_id" not in line:
                    continue
                window = "\n".join(lines[line_no: line_no + 4])
                assert "active_pmap_id" in window, (
                    f"{method.__qualname__} takes the active map's version "
                    f"without checking the map matches"
                )


class TestAFailedCommandIsNotASourceOfTruth:
    """`_resolve_pmapv_id` preferred `lastCommand.user_pmapv_id`, on the
    reasoning that it is "the version the robot last accepted".

    THE ROBOT ACCEPTS A START IT THEN REFUSES TO ACT ON. It records the
    command, sets `error: 224` -- Smart Map localization failed -- and
    stays on the dock. So a wrong version, once sent, is written into
    `lastCommand` BY THE ROBOT and read back here as authoritative.

    That is a feedback loop, and it is why 4.2.2 changed nothing for
    @Thonno. 4.2.2 stopped producing the mismatched map/version pairing;
    by then his robot was holding it, and every retry read it back out
    of `lastCommand` and sent it again.

    His `user_pmapv_id` was byte-identical across four diagnostics
    spanning three releases -- the giveaway nobody read as one.
    """

    @staticmethod
    def _resolve(state, pmap_id):
        from custom_components.roomba_plus.room_cleaning import (
            _resolve_pmapv_id,
        )

        return _resolve_pmapv_id(state, pmap_id)

    #: His shape: the command recorded, and the error it produced.
    HIS_STATE = {
        "lastCommand": {
            "pmap_id": "oGwE49YGTeWffssbEVx65g",
            "user_pmapv_id": "260807T140942",
        },
        "cleanMissionStatus": {"error": 224, "phase": "charge"},
        "pmaps": [{"oGwE49YGTeWffssbEVx65g": "260901T093000"}],
    }

    def test_his_retry_no_longer_reuses_the_failed_version(self) -> None:
        resolved = self._resolve(self.HIS_STATE, "oGwE49YGTeWffssbEVx65g")

        assert resolved != "260807T140942", (
            "the version that produced error 224 must not be sent again"
        )
        assert resolved == "260901T093000"

    def test_a_successful_command_is_still_preferred(self) -> None:
        """`lastCommand` is the better source when it worked -- that was
        never in doubt and must not be lost."""
        state = {
            **self.HIS_STATE,
            "cleanMissionStatus": {"error": 0, "phase": "run"},
        }

        assert self._resolve(state, "oGwE49YGTeWffssbEVx65g") == (
            "260807T140942"
        )

    def test_another_error_does_not_discard_it(self) -> None:
        """Only a localisation failure implicates the version. A full
        bin says nothing about it."""
        state = {
            **self.HIS_STATE,
            "cleanMissionStatus": {"error": 15, "phase": "stop"},
        }

        assert self._resolve(state, "oGwE49YGTeWffssbEVx65g") == (
            "260807T140942"
        )

    def test_a_different_map_still_falls_through(self) -> None:
        """The pre-existing rule: a last command naming another map was
        never a source for this one."""
        state = {
            **self.HIS_STATE,
            "cleanMissionStatus": {"error": 0},
            "pmaps": [{"tM_GAKM5SmyBhqotQtQrtw": "260807T140942"}],
        }

        assert self._resolve(state, "tM_GAKM5SmyBhqotQtQrtw") == (
            "260807T140942"
        )

    def test_nothing_to_fall_back_to_returns_none(self) -> None:
        state = {
            "lastCommand": {
                "pmap_id": "oGwE49YGTeWffssbEVx65g",
                "user_pmapv_id": "260807T140942",
            },
            "cleanMissionStatus": {"error": 224},
            "pmaps": [],
        }

        assert self._resolve(state, "oGwE49YGTeWffssbEVx65g") is None


class TestAZoneIsCleanableByName:
    """`clean_room` refused a zone name as "unknown", and the zone/room
    split is ours rather than the user's -- @mrsnyds has nine named
    regions and eight the service would accept.

    THE OLD EXCLUSION WAS A SYMPTOM FIX. @theChef163's zone went out as
    a ROOM id, untyped; the robot found no such room and finished in 71
    seconds having cleaned nothing. The fault was the missing type.

    Classic never had this problem: it keeps zones in the list and
    records the type in `_type_by_region`. Prime carries the type in the
    id instead, as a `zid_` prefix, which `_send_region_command()` reads
    to set `RegionType.ZID`.

    So the chain is: `available_rooms()` offers `MAP/zid_100`,
    `clean_rooms()` splits at the first `/` and passes `zid_100` on, and
    the send path types it. The same shape `clean_segments()` already
    built, so the two routes now agree.
    """

    @staticmethod
    def _backend(entries):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        backend = PrimeRoomCleaning.__new__(PrimeRoomCleaning)
        backend._data = MagicMock()
        backend._data.blid = "BLID1"
        entry = MagicMock()
        entry.runtime_data.prime_room_names = {}
        entry.options = {}
        backend._config_entry = entry
        backend._all_map_ids = AsyncMock(return_value=["MAP-A"])
        backend._current_map_id = AsyncMock(return_value="MAP-A")
        backend._map_metadata = AsyncMock(
            return_value=SimpleNamespace(rooms_metadata=entries)
        )
        return backend

    @staticmethod
    def _region(room_id, name, region_type):
        from types import SimpleNamespace

        return SimpleNamespace(
            room_id=room_id, name=name, region_type=region_type
        )

    HIS_MAP = None

    def _his_map(self):
        return [
            self._region("10", "Dining Room", "rid"),
            self._region("14", "Kitchen", "rid"),
            self._region("100", "Litter", "zid"),
        ]

    async def test_the_zone_resolves_by_name(self) -> None:
        rooms = await self._backend(self._his_map()).available_rooms()

        assert "Litter" in rooms

    async def test_and_reaches_the_robot_typed_as_a_zone(self) -> None:
        """The end of the chain: what `_send_region_command` receives
        must start with the prefix it checks."""
        from custom_components.roomba_plus.room_cleaning import ZID_PREFIX

        rooms = await self._backend(self._his_map()).available_rooms()
        _map, region = rooms["Litter"].split("/", 1)

        assert region.startswith(ZID_PREFIX)

    async def test_rooms_are_untouched(self) -> None:
        """A room must never acquire the prefix -- that would be
        @theChef163's fault in reverse."""
        from custom_components.roomba_plus.room_cleaning import ZID_PREFIX

        rooms = await self._backend(self._his_map()).available_rooms()

        for name in ("Dining Room", "Kitchen"):
            assert not rooms[name].split("/", 1)[1].startswith(ZID_PREFIX)

    async def test_the_id_matches_what_the_button_path_builds(self) -> None:
        """Both routes have to agree, or a zone cleans from the selector
        and not from the service."""
        rooms = await self._backend(self._his_map()).available_rooms()

        assert rooms["Litter"] == "MAP-A/zid_100"


class TestOnlyTheMapTheRobotCanReach:
    """A robot can only clean the map it is standing on. Offering rooms
    from the others offers commands that cannot succeed: the robot
    accepts the start, fails to localise, and sits on the dock with
    error 224.

    @Thonno hit that three releases running, each time with the robot on
    its own dock having moved nowhere. His second map is his father's
    house, where the robot used to live -- he will never clean it from
    Home Assistant, and said so.

    NOT `active_pmap_id`. That means "most recently updated", not "where
    the robot is". @ScenicSystemsLLC checked it directly on a two-map
    Braava: two missions against the Second Floor map, fresh reads after
    each, and the active map stayed "master bathroom" throughout.
    Running a mission does not bump that timestamp.

    The order is: an explicit choice where a map selector exists, then
    what the robot says it is on, then what it last said, then every map
    when it has never said anything -- the pre-existing behaviour, kept
    so a robot that never reports a location is no worse off.
    """

    @staticmethod
    async def _offer(maps, *, on_map=None, chosen=None):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.room_cleaning import _maps_to_offer

        backend = MagicMock()
        backend.where_the_robot_is = AsyncMock(
            return_value=(on_map, on_map is not None)
        )
        backend._config_entry.runtime_data.prime_selected_map_id = chosen
        return await _maps_to_offer(backend, maps)

    async def test_one_map_is_always_offered(self) -> None:
        """Most robots. The rule must not cost them anything."""
        assert await self._offer(["M1"]) == ["M1"]
        assert await self._offer(["M1"], on_map=None) == ["M1"]

    async def test_the_robots_own_map_wins(self) -> None:
        assert await self._offer(["M1", "M2"], on_map="M2") == ["M2"]

    async def test_the_other_map_is_not_offered(self) -> None:
        """@Thonno's father's house."""
        assert "M1" not in await self._offer(["M1", "M2"], on_map="M2")

    async def test_an_explicit_choice_outranks_the_robot(self) -> None:
        """@ScenicSystemsLLC's purpose-trained map: the robot is in the
        same home either way, and the user knows which map they mean."""
        offered = await self._offer(["M1", "M2"], on_map="M2", chosen="M1")

        assert offered == ["M1"]

    async def test_a_choice_naming_a_vanished_map_is_ignored(self) -> None:
        """Stored options outlive the maps they name -- one tester's
        zone data still points at a map his robot no longer has."""
        offered = await self._offer(["M1", "M2"], on_map="M2", chosen="GONE")

        assert offered == ["M2"]

    async def test_saying_nothing_falls_back_to_everything(self) -> None:
        """The pre-existing behaviour. A robot that never reports a
        location must not lose access to its rooms as well."""
        assert await self._offer(["M1", "M2"]) == ["M1", "M2"]


class TestEveryOfferingMethodNarrows:
    """Four methods offer names to the user: `available_rooms()` and
    `get_segments()`, on each generation. All four must narrow to the
    map the robot can reach, or the flat-list problem survives in
    whichever one was missed.

    IT WAS MISSED ONCE ALREADY. The first pass narrowed the room lists
    and left zones alone -- and zones were what @chairstacker was
    picking from when he was refused. `get_segments()` inherits the
    room narrowing through `available_rooms()`, but adds zones from
    their own source, so inheriting was not enough.

    Resolution methods deliberately do NOT narrow: `_region_to_map()`,
    `_named_regions_across_maps()` and `clean_segments()` translate ids
    that already exist rather than offering new ones, and an id from
    another map must still resolve.
    """

    OFFERING = ("available_rooms", "get_segments")

    def test_both_generations_narrow_both_methods(self) -> None:
        import ast
        import inspect

        from custom_components.roomba_plus import room_cleaning

        tree = ast.parse(inspect.getsource(room_cleaning))
        checked = 0
        for cls in [n for n in tree.body if isinstance(n, ast.ClassDef)]:
            if cls.name == "RoomCleaningBackend":
                continue  # abstract, no body to narrow
            for member in cls.body:
                if not isinstance(
                    member, (ast.FunctionDef, ast.AsyncFunctionDef)
                ):
                    continue
                if member.name not in self.OFFERING:
                    continue
                checked += 1
                assert "_maps_to_offer" in ast.unparse(member), (
                    f"{cls.name}.{member.name} offers names without "
                    f"narrowing to the reachable map"
                )

        assert checked == 4, f"expected 4 offering methods, found {checked}"

    def test_narrowing_fails_open(self) -> None:
        """A backend that cannot say which maps exist must keep offering
        what it always offered. Narrowing to nothing would turn an
        unanswerable question into an empty room list."""
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
            PrimeRoomCleaning,
        )

        for method in (
            PrimeRoomCleaning.get_segments,
            ClassicRoomCleaning.get_segments,
        ):
            source = inspect.getsource(method)
            assert "_offerable_maps: list[str] | None = None" in source
            assert "contextlib.suppress(Exception)" in source


class TestACachedNameKeepsItsMap:
    """A zone can have a name and no floor, and both of
    @chairstacker's symptoms follow from that.

    TWO SOURCES FILL THE NAME, ONE RECORDS THE MAP.
    `_named_regions_across_maps()` reads region names per map from the
    cloud and notes which map each came from. The floor-plan build also
    produces names -- rooms and zones from the map bundle -- and wrote
    them into a flat id->name dict, dropping the map it had been handed
    as an argument.

    So a zone known only from the cache had no map, and:

      - the map narrowing could not place it, so every zone stayed in
        the list whichever map he selected
      - and `clean_rooms()` refused it as "not currently reporting which
        map it is on"

    One discarded value, two symptoms. The information was never
    missing; it was thrown away one line after being used.
    """

    def test_the_container_carries_the_mapping(self) -> None:
        import dataclasses

        from custom_components.roomba_plus.models import RoombaData

        names = {f.name for f in dataclasses.fields(RoombaData)}

        assert "prime_room_names" in names
        assert "prime_room_map_ids" in names

    def test_the_floor_plan_build_writes_both(self) -> None:
        """It has `p2map_id` as an argument, so every name it adds
        belongs to that map. Writing one and not the other is the bug."""
        import inspect

        from custom_components.roomba_plus import prime_room_map

        source = inspect.getsource(prime_room_map)

        assert "runtime.prime_room_names = existing" in source
        assert "runtime.prime_room_map_ids = _map_ids" in source

    def test_the_build_does_not_overwrite_a_known_map(self) -> None:
        """The per-map cloud lookup is the stronger evidence; this fills
        the gaps it leaves rather than replacing it."""
        import inspect

        from custom_components.roomba_plus import prime_room_map

        source = inspect.getsource(prime_room_map)

        assert "_map_ids.setdefault(str(_region_id), p2map_id)" in source

    def test_the_backend_merges_it(self) -> None:
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        source = inspect.getsource(PrimeRoomCleaning.get_segments)

        assert "prime_room_map_ids" in source
        assert "prime_names_by_map(runtime)" in source

    def test_the_direct_lookup_keeps_precedence(self) -> None:
        """`setdefault` on both sides: whichever ran first wins, and the
        per-map lookup runs first."""
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        source = inspect.getsource(PrimeRoomCleaning.get_segments)
        direct = source.index("_named_regions_across_maps()")
        cached = source.index("prime_room_map_ids")

        assert direct < cached


class TestPrimeHonoursTheCleaningModeSelect:
    """The Cleaning mode dropdown had one reader: Classic's
    `clean_rooms()`. A Prime robot showed the control, accepted a
    change, and then cleaned in whatever mode it was already in
    (@chairstacker, whose robot mops).

    The value was never missing -- `_selected_cleaning_mode()` reads it
    from the entity state and works the same for both. Only one
    generation asked.
    """

    def test_both_generations_consult_the_select(self) -> None:
        import ast
        import inspect

        from custom_components.roomba_plus import room_cleaning

        tree = ast.parse(inspect.getsource(room_cleaning))
        by_class = {
            cls.name: ast.unparse(cls)
            for cls in tree.body
            if isinstance(cls, ast.ClassDef)
        }

        for generation in ("PrimeRoomCleaning", "ClassicRoomCleaning"):
            assert "_selected_cleaning_mode" in by_class[generation], (
                f"{generation} never reads the cleaning mode select"
            )

    def test_prime_reads_it_at_the_single_send_point(self) -> None:
        """Every Prime region command goes through
        `_send_region_command()`, so a path added later inherits the
        fallback rather than quietly missing it."""
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        source = inspect.getsource(PrimeRoomCleaning._send_region_command)

        assert "_selected_cleaning_mode" in source

class TestAParkedPrimeRobotStillSaysWhereItIs:
    """A Prime robot reports its map while it is relocalised. Docked
    between missions it reports nothing -- which is exactly when a user
    is standing in the interface picking a room.

    So "follow the robot" offered every map and narrowed nothing for a
    robot sitting on its dock, and the only setting that worked was
    choosing a map by hand (@chairstacker, who concluded the
    follow-the-robot option was pointless -- which it was, in the state
    he was using it).

    WHERE IT LAST WORKED IS WHERE IT IS STANDING, unless somebody
    carried it. Weaker than a live reading, much better than nothing,
    and the caller already marks this branch as not-live.

    NOT IF THAT COMMAND FAILED. @Thonno's Classic robot stored our own
    rejected commands and handed them back as its location, which is how
    a wrong map survived three releases. The guard 4.2.2 put on the map
    version applies here to the map itself.
    """

    @staticmethod
    def _map_id(shadows):
        import asyncio
        from types import SimpleNamespace

        from custom_components.roomba_plus.room_cleaning import (
            PrimeRoomCleaning,
        )

        backend = PrimeRoomCleaning.__new__(PrimeRoomCleaning)
        backend._data = SimpleNamespace(
            prime_status_coordinator=SimpleNamespace(data=shadows)
        )
        return asyncio.run(backend._current_map_id())

    def test_a_live_reading_wins(self) -> None:
        assert self._map_id({
            "ro-currentstate": {"cleanMissionStatus": {"p2mapId": "LIVE"}},
            "rw-software": {"lastCommand": {"pmap_id": "OLD"}},
        }) == "LIVE"

    def test_parked_falls_back_to_the_last_command(self) -> None:
        assert self._map_id({
            "ro-currentstate": {"cleanMissionStatus": {"error": 0}},
            "rw-software": {"lastCommand": {"p2map_id": "MAP-A"}},
        }) == "MAP-A"

    def test_a_localisation_failure_is_not_a_location(self) -> None:
        """The command that produced 224 is evidence of where the robot
        is NOT. Handing it back is how the fault repeats itself."""
        assert self._map_id({
            "ro-currentstate": {"cleanMissionStatus": {"error": 224}},
            "rw-software": {"lastCommand": {"p2map_id": "WRONG-MAP"}},
        }) is None

    def test_nothing_known_stays_nothing(self) -> None:
        assert self._map_id({"ro-currentstate": {}}) is None
        assert self._map_id({}) is None


class TestNameAndMapUseTheSamePrecedence:
    """One loop, two dictionaries, opposite rules.

    `rooms` is keyed by NAME and skips an entry whose name is already
    taken, so the first map processed wins -- the active one. The map
    assignment one line below is keyed by REGION ID and was plainly
    assigned, so the LAST entry won -- the non-active one.

    A region id present on both maps therefore took its NAME from the
    active map and its MAP from the other. The command went out with a
    correct region id, the wrong map, and that map's version alongside
    it: a closed, consistent, wrong answer.

    THAT IS WHY IT LOOKED INTERMITTENT. Whether it bit depended on which
    rooms were picked -- a name unique to the active map was fine, one
    whose id was reused on the other map was not. @Thonno reproduced it
    deliberately and captured the diagnostics immediately: the same room
    worked on one map and failed on the other with error 224, after four
    theories of mine had each been ruled out by one of his messages.
    """

    @staticmethod
    def _resolve(entries):
        """The loop's shape, as the fix leaves it."""
        rooms: dict[str, str] = {}
        pmap_by_region: dict[str, str] = {}
        for rid, name, pmap_id in entries:
            if name in rooms:
                continue
            rooms[name] = rid
            pmap_by_region.setdefault(rid, pmap_id)
        return rooms, pmap_by_region

    #: Region 22 and region 1 exist on both of @Thonno's maps under
    #: different names. The active map is listed first.
    ENTRIES = [
        ("22", "Studio", "tM_GAK"),
        ("1", "Corridoio", "tM_GAK"),
        ("22", "Bagno principale", "oGwE"),
        ("1", "Ingresso", "oGwE"),
    ]

    def test_a_room_goes_to_the_map_it_was_named_on(self) -> None:
        rooms, by_region = self._resolve(self.ENTRIES)

        assert by_region[rooms["Studio"]] == "tM_GAK"
        assert by_region[rooms["Corridoio"]] == "tM_GAK"

    def test_the_code_uses_setdefault_not_assignment(self) -> None:
        """The distinction is the whole bug: assignment lets the last
        map overwrite, and the two dictionaries stop agreeing."""
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
        )

        source = inspect.getsource(ClassicRoomCleaning.available_rooms)

        # Keyed by the bare id since a zone's id carries its type
        # (@FJSoninC): `clean_rooms()` strips the prefix before looking up.
        assert "self._pmap_by_region.setdefault(bare, pmap_id)" in source
        assert "self._pmap_by_region[bare] = pmap_id" not in source
        assert "self._pmap_by_region[rid] = pmap_id" not in source

    def test_a_region_only_on_the_other_map_still_resolves(self) -> None:
        """Narrowing the precedence must not lose ids the active map
        does not have."""
        rooms, by_region = self._resolve(
            [*self.ENTRIES, ("19", "Ripostiglio", "oGwE")]
        )

        assert by_region[rooms["Ripostiglio"]] == "oGwE"


class TestClassicRecordsWhatItSendsToo:
    """The Prime region command records its payload; Classic's two send
    paths did not. So a Classic robot that accepted a command and did
    nothing left no record of whether one went out, or with what --
    which is the first question every silent-failure report asks, and
    the one that cost four rounds with one tester.

    It also answers the map question directly: the summary carries
    `pmap_id` and `user_pmapv_id`, so a download after a localisation
    failure shows which map the command named without needing the robot
    to be asked.
    """

    def test_both_classic_sends_record(self) -> None:
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
        )

        for method in (
            ClassicRoomCleaning.clean_rooms,
            ClassicRoomCleaning.clean_segments,
        ):
            assert "record_command(" in inspect.getsource(method), (
                method.__name__
            )

    def test_the_summary_keeps_map_version_and_regions(self) -> None:
        from custom_components.roomba_plus.command_record import _summarise

        out = _summarise({
            "ordered": True,
            "pmap_id": "MAP-A",
            "user_pmapv_id": "260807T140942",
            "regions": [
                {"region_id": "22", "type": "rid", "params": {"x": 1}},
                {"region_id": "1", "type": "rid", "params": {}},
            ],
        })

        assert out["pmap_id"] == "MAP-A"
        assert out["user_pmapv_id"] == "260807T140942"
        assert out["regions"] == ["22", "1"]

    def test_the_per_region_params_are_left_out(self) -> None:
        """They are long and say nothing about whether the command was
        sent, which is what the record exists for."""
        from custom_components.roomba_plus.command_record import _summarise

        out = _summarise({
            "regions": [{"region_id": "22", "params": {"twoPass": True}}],
        })

        assert out["regions"] == ["22"]

    def test_classic_claims_nothing_about_the_result(self) -> None:
        """`send_command` returns nothing to check, so `ok` stays None:
        sent, result unknown. Recording True would be a claim we cannot
        support."""
        import inspect

        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
        )

        source = inspect.getsource(ClassicRoomCleaning.clean_rooms)
        block = source[source.index("record_command("):]

        assert "ok=" not in block[:200]


class TestTheRoomListSurvivesACloudOutage:
    """Two methods on the same class offer the same rooms, and only one
    of them worked without the cloud.

    `available_rooms()` starts from the saved zone data, so cleaning by
    name kept working. `get_segments()` returned nothing, so the
    dropdown emptied. The same rooms reachable one way and absent the
    other, at the same moment, is an inconsistency no user could
    explain.

    A PRECAUTION, NOT A FIX: nobody reported it. It is here because the
    two methods disagreed, found by walking the early-return pattern
    rather than by waiting for a report.

    THE GUARD ITSELF WAS RIGHT. A segment id without a map prefix is
    what produces "this robot has N maps and is not reporting which one"
    when it is sent. The saved data carries `pmap_id` per region, so the
    prefix is known rather than guessed -- and an entry lacking one is
    skipped rather than offered.
    """

    @staticmethod
    def _segments(saved):
        from types import SimpleNamespace

        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
        )

        backend = ClassicRoomCleaning.__new__(ClassicRoomCleaning)
        backend._config_entry = SimpleNamespace(
            options={"smart_zone_data": saved}
        )
        return backend._segments_from_saved_zone_data()

    def test_saved_rooms_are_offered(self) -> None:
        out = self._segments({
            "15": {"name": "Guest Bath", "pmap_id": "MAP-A"},
            "14": {"name": "Hallway", "pmap_id": "MAP-A"},
        })

        assert sorted(s.name for s in out) == ["Guest Bath", "Hallway"]
        assert all(s.id.startswith("MAP-A/") for s in out)

    def test_an_entry_without_a_map_is_skipped(self) -> None:
        """Offering it would put the user back in front of the refusal
        this fallback exists to avoid."""
        out = self._segments({
            "15": {"name": "Guest Bath", "pmap_id": "MAP-A"},
            "99": {"name": "Orphan"},
        })

        assert [s.name for s in out] == ["Guest Bath"]

    def test_an_entry_without_a_name_is_skipped(self) -> None:
        out = self._segments({"99": {"pmap_id": "MAP-A"}})

        assert out == []

    def test_nothing_saved_yields_nothing(self) -> None:
        assert self._segments({}) == []


# ── formerly tests/test_coverage_room_cleaning.py ───────────────────────────────
#
# room_cleaning.py — quality scale, test-coverage.
#
# Starting a room clean on a Classic robot: segments are validated against
# the map they name, rooms on two floors are refused, stale room ids are
# healed through their names, and the start command carries the map and
# its version. A wrong room id would send the robot somewhere else.

def _classic(*, regions=None, by_pmap=None, active="p1", pmapv="v7", labels=None):
    b = rc.ClassicRoomCleaning.__new__(rc.ClassicRoomCleaning)
    b._data = MagicMock()
    b._data.cloud_coordinator = SimpleNamespace(
        active_pmap_id=active,
        regions=regions if regions is not None else [{"id": "3", "name": "Kitchen"},
                                                     {"id": "5", "name": "Hall"}],
        regions_by_pmap=by_pmap if by_pmap is not None else {"p1": {}},
        active_user_pmapv_id=pmapv,
        # What the version is read from since 4.2.13: the cloud record of
        # the map itself (resolve_user_pmapv_id).
        data={"pmaps": [
            {"active_pmapv_details": {"active_pmapv": {"pmap_id": active, "pmapv_id": pmapv}}}
        ] if pmapv and active else []},
    )
    b._config_entry = MagicMock()
    b._config_entry.options = {"smart_zone_labels": labels or {}}
    b._data.roomba_reported_state.return_value = {}
    b._data.roomba = MagicMock()
    b._data.roomba.send_command = AsyncMock()
    b._roomba = b._data.roomba          # as the constructor sets it
    b.where_the_robot_is = AsyncMock(return_value=(None, False))
    return b


def _sent(b):
    cmd, params = b._data.roomba.send_command.await_args.args
    assert cmd == "start"
    return params


def _room(rid, name=""):
    return SimpleNamespace(room_id=rid, name=name, region_type=None)


def _prime(*, versions, metadata=None, region_names=None, meta_error=None, names_error=None):
    robot = MagicMock()
    robot.get_active_map_versions = AsyncMock(return_value=versions)

    async def _meta(mid):
        if meta_error and mid in meta_error:
            raise RuntimeError("cloud")
        return (metadata or {}).get(mid)

    robot.get_map_metadata = AsyncMock(side_effect=_meta)

    async def _names(mid, _version):
        if names_error and mid in names_error:
            raise RuntimeError("cloud")
        return (region_names or {}).get(mid, {})

    robot.get_map_region_names = AsyncMock(side_effect=_names)
    data = MagicMock()
    data.prime_robot = robot
    data.prime_rest = data.prime_robot
    return rc.PrimeRoomCleaning(data, MagicMock())


def _vers(*ids):
    return [{"p2map_id": i, "name": f"Floor {i}"} for i in ids]


class TestClassicCleanSegments:

    @pytest.mark.asyncio
    async def test_rooms_start_on_their_map_with_its_version(self):
        b = _classic()
        await b.clean_segments(["p1_3", "p1_5"])
        p = _sent(b)
        assert p["pmap_id"] == "p1" and p["user_pmapv_id"] == "v7"
        assert [r["region_id"] for r in p["regions"]] == ["3", "5"]
        assert all(r["type"] == "rid" for r in p["regions"])

    @pytest.mark.asyncio
    async def test_no_active_map_is_refused(self):
        b = _classic(active=None)
        with pytest.raises(ServiceValidationError) as exc:
            await b.clean_segments(["p1_3"])
        assert exc.value.translation_key == "no_valid_segments"
        b._data.roomba.send_command.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_rooms_on_two_floors_are_refused(self):
        """One mission cannot span two maps; starting on one would clean
        the wrong rooms on the other."""
        b = _classic(by_pmap={"p1": {}, "p2": {}})
        with pytest.raises(ServiceValidationError) as exc:
            await b.clean_segments(["p1_3", "p2_8"])
        assert exc.value.translation_key == "rooms_different_floors"
        b._data.roomba.send_command.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_segment_of_no_known_map_is_refused(self):
        b = _classic()
        with pytest.raises(ServiceValidationError):
            await b.clean_segments(["elsewhere_3"])
        b._data.roomba.send_command.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_stale_room_id_is_healed_through_its_name(self):
        """The map was retrained: room 9 is gone, the room once labelled
        'Kitchen' is now id 3. Clean the Kitchen, not nothing."""
        b = _classic(labels={"9": "Kitchen"})
        await b.clean_segments(["p1_9"])
        assert [r["region_id"] for r in _sent(b)["regions"]] == ["3"]

    @pytest.mark.asyncio
    async def test_a_stale_id_with_no_name_to_heal_through_is_refused(self):
        b = _classic()
        with pytest.raises(ServiceValidationError):
            await b.clean_segments(["p1_9"])
        b._data.roomba.send_command.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_zones_are_sent_as_zones_and_without_a_map_version(self):
        zid = rc.ZID_PREFIX + "4"
        b = _classic()
        await b.clean_segments([f"p1_{zid}"])
        p = _sent(b)
        assert p["regions"][0]["region_id"] == "4"
        assert p["regions"][0]["type"] != "rid"
        assert "user_pmapv_id" not in p, "the version is only sent with rooms"

    @pytest.mark.asyncio
    async def test_without_a_resolvable_version_rooms_still_start(self):
        b = _classic(pmapv=None)
        await b.clean_segments(["p1_3"])
        assert "user_pmapv_id" not in _sent(b)


class TestPrimeRegionNames:

    @pytest.mark.asyncio
    async def test_names_are_collected_across_maps_first_map_wins(self):
        meta = {"m1": SimpleNamespace(active_p2mapv_id="v1"), "m2": SimpleNamespace(active_p2mapv_id="v2")}
        b = _prime(versions=_vers("m1", "m2"), metadata=meta,
                   region_names={"m1": {"3": "Kitchen"}, "m2": {"3": "Other", "9": "Attic", "": "x"}})
        names = await b._named_regions_across_maps()
        assert names == {"3": "Kitchen", "9": "Attic"}
        assert b._region_map_ids == {"3": "m1", "9": "m2"}

    @pytest.mark.asyncio
    async def test_a_map_that_fails_or_has_no_version_is_skipped(self):
        meta = {"m2": SimpleNamespace(active_p2mapv_id=None, user_p2mapv_id=None),
                "m3": SimpleNamespace(active_p2mapv_id="v3"), "m4": SimpleNamespace(active_p2mapv_id="v4")}
        b = _prime(versions=_vers("m1", "m2", "m3", "m4", "m5"), metadata=meta, meta_error={"m1"},
                   names_error={"m3"}, region_names={"m4": {"7": "Hall"}})
        assert await b._named_regions_across_maps() == {"7": "Hall"}

    @pytest.mark.asyncio
    async def test_map_names_fall_back_to_the_id(self):
        b = _prime(versions=[{"p2map_id": "m1", "name": ""}, "junk", {"p2map_id": "m2", "name": "Upstairs"}])
        assert await b.map_names() == {"m1": "m1", "m2": "Upstairs"}

    @pytest.mark.asyncio
    async def test_an_unreadable_map_list_gives_no_names(self):
        b = _prime(versions=[])
        b._robot.get_active_map_versions = AsyncMock(side_effect=RuntimeError("cloud"))
        assert await b.map_names() == {}
        assert await b._all_map_ids() == []


class TestPrimeRegionToMap:

    @pytest.mark.asyncio
    async def test_a_room_id_on_two_maps_is_left_out(self):
        """An id that exists on two maps cannot say which map to clean."""
        meta = {"m1": SimpleNamespace(rooms_metadata=[_room("3"), _room("4"), _room(None)]),
                "m2": SimpleNamespace(rooms_metadata=[_room("3"), _room("8")])}
        b = _prime(versions=_vers("m1", "m2", "m3"), metadata=meta, meta_error={"m3"})
        assert await b._region_to_map() == {"4": "m1", "8": "m2"}


class TestPrimeWholeHomeRooms:
    """4.4.2: the Prime app cleans the whole home in a chosen mode by
    listing every room of the map (APK_MODUS_RECHERCHE F1)."""

    @pytest.mark.asyncio
    async def test_every_room_of_the_current_map_and_no_zone(self):
        meta = {"m2": SimpleNamespace(rooms_metadata=[
            _room("7", "Kitchen"), _room("8", ""), _room("7", "Kitchen"), _room(None),
            SimpleNamespace(room_id="z1", name="Rug", region_type=SimpleNamespace(value="zid")),
        ])}
        b = _prime(versions=_vers("m2"), metadata=meta)
        b._current_map_id = AsyncMock(return_value="m2")
        assert await b.whole_home_room_ids() == ["m2/7", "m2/8"]

    @pytest.mark.asyncio
    async def test_an_unreadable_map_gives_none(self):
        b = _prime(versions=_vers("m1"), metadata={}, meta_error={"m1"})
        b._current_map_id = AsyncMock(return_value="m1")
        assert await b.whole_home_room_ids() == []

    @pytest.mark.asyncio
    async def test_a_docked_robot_uses_the_map_it_last_named_or_the_only_one(self):
        """4.4.3: docked, a Prime robot names no map, and the Start
        button sent the bare start. The remembered map, else the only
        one; with two maps and no memory, nothing."""
        meta = {m: SimpleNamespace(rooms_metadata=[_room("1", "Hall")]) for m in ("m1", "m2")}

        only = _prime(versions=_vers("m1"), metadata=meta)
        only._current_map_id = AsyncMock(return_value=None)
        only._data.last_known_map_id = None
        assert await only.whole_home_room_ids() == ["m1/1"]

        two = _prime(versions=_vers("m1", "m2"), metadata=meta)
        two._current_map_id = AsyncMock(return_value=None)
        two._data.last_known_map_id = None
        assert await two.whole_home_room_ids() == []
        two._data.last_known_map_id = "m2"
        assert await two.whole_home_room_ids() == ["m2/1"]


class TestPrimeAvailableRooms:

    def _b(self, monkeypatch, current):
        meta = {"m1": SimpleNamespace(rooms_metadata=[_room("3", "Kitchen"), _room("4", "")]),
                "m2": SimpleNamespace(rooms_metadata=[
                    _room("7", "Kitchen"),
                    SimpleNamespace(room_id="z1", name="Rug", region_type=SimpleNamespace(value="zid"))])}
        b = _prime(versions=_vers("m1", "m2"), metadata=meta)
        b._current_map_id = AsyncMock(return_value=current)
        monkeypatch.setattr(rc, "_maps_to_offer", AsyncMock(side_effect=lambda _s, ids: ids))
        b._config_entry.runtime_data.prime_room_names = {}
        return b

    @pytest.mark.asyncio
    async def test_a_duplicate_name_on_the_current_map_wins(self, monkeypatch, caplog):
        rooms = await self._b(monkeypatch, current="m2").available_rooms()
        assert rooms["Kitchen"] == "m2/7"
        assert "more than one map" in caplog.text

    @pytest.mark.asyncio
    async def test_otherwise_the_first_map_keeps_the_name(self, monkeypatch):
        rooms = await self._b(monkeypatch, current="m9").available_rooms()
        assert rooms["Kitchen"] == "m1/3"

    @pytest.mark.asyncio
    async def test_zones_are_marked_and_unnamed_rooms_left_out(self, monkeypatch):
        rooms = await self._b(monkeypatch, current="m1").available_rooms()
        assert rooms["Rug"] == f"m2/{rc.ZID_PREFIX}z1"
        assert "" not in rooms and len(rooms) == 2


class TestSelectedCleaningMode:

    def _entry(self, hass, *, entity_id="select.robbie_mode", state=None):
        # Like a real ConfigEntry: no `hass` of its own. A MagicMock
        # answering `entry.hass` hid that the mode was never read.
        entry = MagicMock()
        del entry.hass
        entry.runtime_data.hass_ref = hass
        entry.runtime_data.blid = "B1"
        if state is not None:
            hass.states.async_set(entity_id, state)
        return entry

    def test_without_hass_there_is_no_mode(self):
        assert rc._selected_cleaning_mode(SimpleNamespace(runtime_data=None)) is None
        assert rc._selected_cleaning_mode(
            SimpleNamespace(runtime_data=SimpleNamespace(hass_ref=None, blid="B1"))
        ) is None

    def test_the_selects_state_gives_the_mode(self, hass, monkeypatch):
        from custom_components.roomba_plus.select_prime import PrimeCleaningModeSelect

        mode_name, mode_value = next(iter(PrimeCleaningModeSelect.MODES.items()))
        monkeypatch.setattr(__import__("homeassistant.helpers.entity_registry", fromlist=["x"]), "async_get",
                            lambda _h: MagicMock(async_get_entity_id=lambda *a: "select.robbie_mode"))
        assert rc._selected_cleaning_mode(self._entry(hass, state=mode_name)) == mode_value

    @pytest.mark.parametrize("connection", ["classic", "prime"])
    def test_the_select_it_reads_is_the_one_registered(self, hass, connection):
        """4.4.3, @homux-tech: Mop selected, Start pressed, the robot
        vacuumed. The reader looked the select up under another unique
        id than the one the select registers, since 4.0.0a37; the tests
        mocked the registry and so never noticed. Real registry here,
        real entity's id."""
        from homeassistant.helpers import entity_registry as er

        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.models import ConnectionType
        from custom_components.roomba_plus.select_prime import PrimeCleaningModeSelect

        entry = self._entry(hass)
        entry.runtime_data.blid = "0123456789ABCDEF"
        entry.runtime_data.connection_type = (
            ConnectionType.CLOUD_ONLY if connection == "prime" else ConnectionType.LOCAL_PUSH
        )
        select = PrimeCleaningModeSelect("0123456789ABCDEF", entry)
        er.async_get(hass).async_get_or_create(
            "select", DOMAIN, select.unique_id, suggested_object_id="robbie_cleaning_mode",
        )
        hass.states.async_set("select.robbie_cleaning_mode", "mop")
        assert rc._selected_cleaning_mode(entry) == 4

    @pytest.mark.parametrize(
        ("connection", "expected"),
        [("classic", 6), ("prime", 32)],
    )
    def test_vacuum_and_mop_uses_this_robots_table(
        self, hass, monkeypatch, connection, expected
    ):
        # A Classic robot sent Prime's 32 for "vacuum and mop" (4.4.2).
        from custom_components.roomba_plus.models import ConnectionType

        monkeypatch.setattr(__import__("homeassistant.helpers.entity_registry", fromlist=["x"]), "async_get",
                            lambda _h: MagicMock(async_get_entity_id=lambda *a: "select.robbie_mode"))
        entry = self._entry(hass, state="vacuum_and_mop")
        entry.runtime_data.connection_type = (
            ConnectionType.CLOUD_ONLY if connection == "prime" else ConnectionType.LOCAL_PUSH
        )
        assert rc._selected_cleaning_mode(entry) == expected

    @pytest.mark.parametrize("entity_id", [None, "select.never_set"])
    def test_a_missing_select_or_state_gives_no_mode(self, hass, monkeypatch, entity_id):
        monkeypatch.setattr(__import__("homeassistant.helpers.entity_registry", fromlist=["x"]), "async_get",
                            lambda _h: MagicMock(async_get_entity_id=lambda *a: entity_id))
        assert rc._selected_cleaning_mode(self._entry(hass)) is None

    def test_a_failing_registry_gives_no_mode(self, hass, monkeypatch):
        monkeypatch.setattr(__import__("homeassistant.helpers.entity_registry", fromlist=["x"]), "async_get", MagicMock(side_effect=RuntimeError("gone")))
        assert rc._selected_cleaning_mode(self._entry(hass)) is None


class TestBackendDefaults:
    """The base class answers 'nothing known' for a backend that does not
    override a lookup — a caller must get an empty answer, not an error."""

    @pytest.mark.asyncio
    async def test_the_base_answers_are_empty(self):
        class _Minimal(rc.RoomCleaningBackend):
            async def available_rooms(self):
                return {}

            async def clean_rooms(self, *a, **k):
                return None

            async def clean_segments(self, *a, **k):
                return None

            async def get_segments(self):
                return []

        b = _Minimal.__new__(_Minimal)
        assert await rc.RoomCleaningBackend.map_names(b) == {}
        assert await rc.RoomCleaningBackend._all_map_ids(b) == []
        assert await rc.RoomCleaningBackend._current_map_id(b) is None
        assert await rc.RoomCleaningBackend.where_the_robot_is(b) == (None, False)


class TestMapUpdatingGuard:
    """While the robot rebuilds its map, region ids are in flux: a room
    command sent now can target a room that no longer exists on arrival."""

    def test_prime_refuses_while_the_map_updates(self):
        b = _prime(versions=[])
        b._data.prime_status_coordinator = SimpleNamespace(
            data={"ro-currentstate": {"cleanMissionStatus": {"notReady": rc.MAP_UPDATING_NOT_READY}}})
        with pytest.raises(ServiceValidationError):
            b._raise_if_map_updating()

    def test_prime_without_state_does_not_refuse(self):
        b = _prime(versions=[])
        b._data.prime_status_coordinator = None
        b._raise_if_map_updating()   # must not raise

    @pytest.mark.parametrize("not_ready,refused", [
        (rc.MAP_UPDATING_NOT_READY, True), (0, False), ("odd", False)])
    def test_classic_refuses_only_for_the_map_update_bit(self, not_ready, refused):
        b = _classic()
        b._data.roomba_reported_state.return_value = {"cleanMissionStatus": {"notReady": not_ready}}
        if refused:
            with pytest.raises(ServiceValidationError) as exc:
                b._raise_if_map_updating()
            assert exc.value.translation_key == "map_updating"
        else:
            b._raise_if_map_updating()


class TestPrimeWithoutRobot:

    @pytest.mark.asyncio
    async def test_no_robot_means_no_names(self):
        b = _prime(versions=[])
        b._robot = None
        assert await b.map_names() == {}
        assert await b._named_regions_across_maps() == {}


class TestOneVersionForEveryRoomCommand:
    """#183 (@cburrell16): a single-map i-series on lewis 22.52.10 failed
    every room clean with error 224 -- "Smart Map localization failed",
    never left the dock -- because every room command carried the map's
    uncommitted version 260913T011853. The iRobot app and his favourites
    sent 250610T143229 and worked.

    Four senders, three orders: `clean_room`/`clean_area` asked the cloud
    (active map only, and the wrong field of it), `send_command` and the
    repeat button never asked the cloud at all and fell through to the
    robot's own `pmaps`. All of them go through resolve_user_pmapv_id now.
    """

    @pytest.fixture(autouse=True)
    def _no_command_watch(self, monkeypatch):
        """These tests are about what is sent; the watch after it (4.6.0)
        is tested in test_services and would leave a coroutine behind on
        a MagicMock entry."""
        from unittest.mock import MagicMock as _MagicMock

        from custom_components.roomba_plus import services as _services

        monkeypatch.setattr(_services, "watch_for_swallowed_command", _MagicMock())


    _MAP = "ejhUEjqiTK2h2KedgFwzqQ"
    _GOOD = "250610T143229"
    _BAD = "260913T011853"

    def _cloud(self, **extra):
        return {"pmaps": [{
            "active_pmapv_details": {"active_pmapv": {
                "pmap_id": self._MAP, "pmapv_id": self._GOOD, "last_user_pmapv_id": self._BAD,
            }},
        }], **extra}

    def test_the_cloud_active_version_wins_over_everything_local(self):
        state = {
            "pmaps": [{self._MAP: self._BAD}],
            "lastCommand": {"pmap_id": self._MAP, "user_pmapv_id": self._BAD},
        }
        assert rc.resolve_user_pmapv_id(state, self._cloud(), self._MAP) == self._GOOD

    def test_without_cloud_a_stored_app_version_beats_the_robots_own(self):
        """The robot's `pmaps` is the uncommitted version. A dock or stop
        replaces `lastCommand`, so without the cloud this fell straight
        through to it."""
        state = {
            "pmaps": [{self._MAP: self._BAD}],
            "lastCommand": {"command": "dock"},
            "cleanSchedule2": [{"cmd": {"pmap_id": self._MAP, "user_pmapv_id": self._GOOD}}],
        }
        assert rc.resolve_user_pmapv_id(state, None, self._MAP) == self._GOOD

    def test_a_favourite_counts_as_a_stored_app_version(self):
        """Cloud data without a version for the map, but with favourites."""
        cloud = {"pmaps": [], "favorites": [
            {"commanddefs": [{"pmap_id": self._MAP, "user_pmapv_id": self._GOOD}]},
            {"commanddefs": [{"pmap_id": "other", "user_pmapv_id": "999999T999999"}]},
            "junk",
        ]}
        state = {"pmaps": [{self._MAP: self._BAD}]}
        assert rc.resolve_user_pmapv_id(state, cloud, self._MAP) == self._GOOD

    def test_the_newest_stored_version_wins(self):
        """An older favourite may predate a map edit."""
        state = {"cleanSchedule2": [
            {"cmd": {"pmap_id": self._MAP, "user_pmapv_id": "240101T000000"}},
            {"cmd": {"pmap_id": self._MAP, "user_pmapv_id": self._GOOD}},
            {"cmd": None}, "junk",
        ]}
        assert rc.resolve_user_pmapv_id(state, None, self._MAP) == self._GOOD

    def test_a_version_the_app_stored_comes_before_the_last_command(self):
        """4.2.14: the app's stored version is the one source right in
        every report (#183, @FJSoninC's j7+, @ScenicSystemsLLC's S9+).
        The last command may be one of ours, with a version the robot
        took but will fail on the next time."""
        state = {
            "lastCommand": {"pmap_id": self._MAP, "user_pmapv_id": "LAST"},
            "cleanSchedule2": [{"cmd": {"pmap_id": self._MAP, "user_pmapv_id": self._GOOD}}],
        }
        assert rc.resolve_user_pmapv_id(state, None, self._MAP) == self._GOOD

    def test_without_a_stored_version_a_matching_last_command_still_counts(self):
        state = {"lastCommand": {"pmap_id": self._MAP, "user_pmapv_id": "LAST"},
                 "pmaps": [{self._MAP: self._BAD}]}
        assert rc.resolve_user_pmapv_id(state, None, self._MAP) == "LAST"

    def test_the_robots_own_version_is_the_last_resort(self):
        state = {"pmaps": [{self._MAP: self._BAD}]}
        assert rc.resolve_user_pmapv_id(state, None, self._MAP) == self._BAD
        assert rc.resolve_user_pmapv_id({}, None, self._MAP) is None
        assert rc.resolve_user_pmapv_id(state, None, None) is None

    def test_cloud_data_is_read_defensively(self):
        entry = MagicMock()
        entry.runtime_data.cloud_coordinator.data = {"pmaps": []}
        assert rc.cloud_data_of(entry) == {"pmaps": []}
        entry.runtime_data.cloud_coordinator.data = MagicMock()
        assert rc.cloud_data_of(entry) is None
        assert rc.cloud_data_of(None) is None

    @pytest.mark.asyncio
    async def test_clean_area_sends_the_active_version(self):
        """The reported path, end to end through the Classic backend."""
        b = _classic(active=self._MAP, by_pmap={self._MAP: {}})
        b._data.cloud_coordinator.data = self._cloud()
        b._data.roomba_reported_state.return_value = {"pmaps": [{self._MAP: self._BAD}]}

        await b.clean_segments([f"{self._MAP}_3"])

        assert _sent(b)["user_pmapv_id"] == self._GOOD

    @pytest.mark.asyncio
    async def test_repeat_last_mission_sends_the_active_version(self):
        from custom_components.roomba_plus import button as btn

        b = btn.RepeatLastMissionButton.__new__(btn.RepeatLastMissionButton)
        b.vacuum = MagicMock(send_command=AsyncMock())
        b.vacuum_state = {
            "pmaps": [{self._MAP: self._BAD}],
            "lastCommand": {"command": "start", "pmap_id": self._MAP,
                            "user_pmapv_id": self._BAD, "regions": [{"region_id": "3"}]},
            "cleanMissionStatus": {"error": 224},
        }
        b._config_entry = MagicMock()
        b._config_entry.runtime_data.cloud_coordinator.data = self._cloud()

        await b.async_press()

        _cmd, params = b.vacuum.send_command.await_args.args
        assert params["user_pmapv_id"] == self._GOOD

    def test_no_sender_resolves_the_version_any_other_way(self):
        """Only room_cleaning calls the resolver -- clean_rooms,
        clean_segments and refresh_command_version, which the favourite,
        repeat and send_command paths use (4.7.0b4) -- and nothing reaches
        for the old pieces directly."""
        import pathlib

        root = pathlib.Path("custom_components/roomba_plus")
        callers = sorted(
            p.name for p in root.glob("*.py")
            if "resolve_user_pmapv_id(" in p.read_text()
            and p.name not in ("diagnostics.py",)
        )
        assert callers == ["room_cleaning.py"]
        for p in root.glob("*.py"):
            text = p.read_text()
            if p.name == "room_cleaning.py":
                text = text.replace("def _resolve_pmapv_id(", "")
                text = text.replace('("robot state", _resolve_pmapv_id(', "")
            assert "_resolve_pmapv_id(" not in text, p.name
            assert ".active_user_pmapv_id" not in text or p.name == "cloud_coordinator.py", p.name


class TestTheAppsStoredVersionComesFirst:
    """4.2.14. The version in a favourite or schedule was right in every
    report: #183, @FJSoninC's j7+, @ScenicSystemsLLC's S9+."""

    def _cloud(self, favourite_version):
        return {
            "pmaps": [{
                "pmap_id": "9HqCcpz", "active_pmapv_id": "260918T205534",
                "user_pmapv_id": "260901T160723",
                "active_pmapv_details": {"active_pmapv": {
                    "pmap_id": "9HqCcpz", "pmapv_id": "260918T205534",
                    "last_user_pmapv_id": "260901T160723", "creator": "robot",
                }},
            }],
            "favorites": [{"commanddefs": [
                {"pmap_id": "9HqCcpz", "user_pmapv_id": favourite_version,
                 "regions": [{"region_id": "10"}]},
            ]}],
        }

    def test_walle_sends_what_its_favourites_send(self):
        """@ScenicSystemsLLC: clean_room sent the robot's 260918T205534 and
        failed; the favourite sent 260901T160723 and worked."""
        state = {"lastCommand": {"pmap_id": "9HqCcpz", "user_pmapv_id": "260918T205534"},
                 "cleanMissionStatus": {"error": 224}}
        assert rc.resolve_user_pmapv_id(state, self._cloud("260901T160723"), "9HqCcpz") == "260901T160723"

    def test_a_favourite_for_another_map_is_not_taken(self):
        cloud = self._cloud("260901T160723")
        cloud["favorites"][0]["commanddefs"][0]["pmap_id"] = "other"
        assert rc.resolve_user_pmapv_id({}, cloud, "9HqCcpz") == "260901T160723"   # root user_pmapv_id

    def test_the_app_version_beats_the_cloud_when_they_disagree(self):
        """The order itself: with cloud data present, a stored version
        that differs from the cloud's is the one sent."""
        cloud = self._cloud("260801T000000")
        cloud["pmaps"][0]["active_pmapv_details"]["active_pmapv"]["creator"] = "user"
        assert rc.resolve_user_pmapv_id({}, cloud, "9HqCcpz") == "260801T000000"


class TestAScheduleGivesWayToANewerMap:
    """4.9.3. Schedules with rooms are written by Roomba+ too (#336), and
    keep the map version of the day they were written."""

    _MAP = "P"
    _OLD = "260801T000000"
    _EDITED = "260918T160000"

    def _state(self):
        return {"cleanSchedule2": [{"cmd": {"pmap_id": self._MAP, "user_pmapv_id": self._OLD}}]}

    def _cloud(self, creator, **root):
        return {"pmaps": [{"pmap_id": self._MAP, **root, "active_pmapv_details": {
            "active_pmapv": {"pmap_id": self._MAP, "pmapv_id": self._EDITED, "creator": creator},
        }}]}

    @pytest.mark.parametrize("creator, root, expected", [
        ("user", {}, _EDITED),
        ("robot", {"user_pmapv_id": "260901T000000"}, "260901T000000"),
        # The robot's own version is newer after every mission and fails.
        ("robot", {}, _OLD),
        (None, {}, _OLD),
        # The schedule is the newer one: the cloud data lags behind.
        ("robot", {"user_pmapv_id": "260701T000000"}, _OLD),
    ])
    def test_only_a_newer_version_of_the_user_goes_first(self, creator, root, expected):
        assert rc.resolve_user_pmapv_id(
            self._state(), self._cloud(creator, **root), self._MAP) == expected

    @pytest.mark.asyncio
    async def test_clean_room_after_a_map_edit(
        self, hass, monkeypatch, enable_custom_integrations,
    ):
        """From the action to the robot: the map was edited after the
        schedule was written."""
        from tests.fake_classic_robot import FakeClassicRobot
        from tests.replay import Replay, smart_map

        replay = Replay(hass, monkeypatch)
        robot = FakeClassicRobot(replay.blid)
        await replay.setup(
            {"cap": {"pmaps": 5}, "pmaps": [{self._MAP: "260920T080000"}], "batPct": 100,
             "cleanSchedule2": [{
                 "enabled": True, "type": 0, "start": {"day": [1], "hour": 9, "min": 0},
                 "cmd": {"command": "start", "ordered": 1, "pmap_id": self._MAP,
                         "user_pmapv_id": self._OLD,
                         "regions": [{"region_id": "2", "type": "rid", "params": {}}]}}],
             "cleanMissionStatus": {"cycle": "none", "phase": "charge", "nMssn": 4, "error": 0,
                                    "notReady": 0, "mssnStrtTm": 0, "initiator": "none"}},
            cloud_pmaps=smart_map(self._MAP, [("2", "Kitchen", 300)]), robot=robot,
        )
        try:
            before = len(robot.commands)
            await hass.services.async_call(
                "roomba_plus", "clean_room",
                {"entity_id": replay.vacuum_entity_id, "room_name": "Kitchen"}, blocking=True)
            await hass.async_block_till_done()
            (command,) = robot.commands[before:]
            assert command["user_pmapv_id"] == self._EDITED
        finally:
            await replay.unload()


class TestAVersionThatFailedIsPassedOver:
    """4.2.14, review: a favourite can predate a map edit. Without an
    escape, step 1 would send its version on every attempt, and each
    attempt would end in error 224."""

    _STALE = "250101T000000"
    _ACTIVE = "260920T100000"

    def _cloud(self):
        return {
            "pmaps": [{
                "pmap_id": "P", "active_pmapv_id": self._ACTIVE,
                "active_pmapv_details": {"active_pmapv": {
                    "pmap_id": "P", "pmapv_id": self._ACTIVE, "creator": "user",
                }},
            }],
            "favorites": [{"commanddefs": [
                {"pmap_id": "P", "user_pmapv_id": self._STALE},
            ]}],
        }

    def _state(self, version, error=224, pmap_id="P"):
        return {"lastCommand": {"pmap_id": pmap_id, "user_pmapv_id": version},
                "cleanMissionStatus": {"error": error}}

    def test_the_stale_favourite_goes_first(self):
        assert rc.resolve_user_pmapv_id({}, self._cloud(), "P") == self._STALE

    def test_after_it_failed_the_cloud_is_tried(self):
        assert rc.resolve_user_pmapv_id(self._state(self._STALE), self._cloud(), "P") == self._ACTIVE

    def test_a_failure_with_another_error_changes_nothing(self):
        assert rc.resolve_user_pmapv_id(self._state(self._STALE, error=0), self._cloud(), "P") == self._STALE

    def test_a_failure_on_another_map_changes_nothing(self):
        assert rc.resolve_user_pmapv_id(self._state(self._STALE, pmap_id="Q"), self._cloud(), "P") == self._STALE

    def test_when_every_source_says_the_failed_one_none_is_sent(self):
        """#294: the zone button sends no version and works; sending the
        failed one again failed again on every attempt."""
        cloud = self._cloud()
        cloud["favorites"][0]["commanddefs"][0]["user_pmapv_id"] = self._ACTIVE
        assert rc.resolve_user_pmapv_id(self._state(self._ACTIVE), cloud, "P") is None

    def test_his_j8_without_an_account(self):
        """#294 (@travheintz, j8+, local only): a schedule from October is
        the one version known; after it failed the next clean_room goes
        without one, and the next after that tries it again only once the
        224 has cleared."""
        state = {
            "cleanSchedule2": [{"cmd": {"pmap_id": "P", "user_pmapv_id": "261028T182112"}}],
            "lastCommand": {"pmap_id": "P", "user_pmapv_id": "261028T182112"},
            "cleanMissionStatus": {"error": 224},
        }
        assert rc.resolve_user_pmapv_id(state, None, "P") is None
        state["cleanMissionStatus"]["error"] = 0
        assert rc.resolve_user_pmapv_id(state, None, "P") == "261028T182112"

    def test_without_a_version_nothing_is_sent(self):
        assert rc.resolve_user_pmapv_id({}, {}, "P") is None


class TestARenamedRoomCanBeCleanedByItsNewName:
    """I8 (card 2.5.0 review): a room renamed under Zone management shows
    its alias everywhere -- select, rooms map, card -- and `clean_room`
    answered "Unknown room(s)" for it."""

    @staticmethod
    def _backend(aliases):
        from types import SimpleNamespace
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.const import CONF_SMART_ZONE_ALIASES
        from custom_components.roomba_plus.room_cleaning import ClassicRoomCleaning

        coordinator = MagicMock()
        coordinator.data = {"pmaps": []}
        coordinator.regions = [
            {"id": "3", "name": "Kitchen", "pmap_id": "M"},
            {"id": "5", "name": "Hall", "pmap_id": "M"},
        ]
        coordinator.zones = []
        coordinator.regions_by_pmap = {}
        coordinator.active_pmap_id = "M"
        # Through the constructor (AGENTS.md rule 3; review, C6).
        return ClassicRoomCleaning(
            SimpleNamespace(cloud_coordinator=coordinator, roomba=MagicMock()),
            SimpleNamespace(options={CONF_SMART_ZONE_ALIASES: aliases}),
        )

    @pytest.mark.asyncio
    async def test_the_alias_resolves_and_the_original_still_does(self):
        rooms = await self._backend({"3": "Cooking"}).available_rooms()

        assert rooms["Cooking"] == "3"
        assert rooms["Kitchen"] == "3", "automations written before the rename"

    @pytest.mark.asyncio
    async def test_the_service_matcher_finds_it(self):
        from custom_components.roomba_plus.room_cleaning import match_room_names

        rooms = await self._backend({"3": "Küche"}).available_rooms()

        assert match_room_names(rooms, ["kuche"]) == (["3"], [])

    @pytest.mark.asyncio
    async def test_every_name_the_room_select_shows_reaches_its_region(self):
        """#292 (@travisboss, i8+): "Living Room" named here for region 1
        took the account's "Living Room" of region 6; region 6 was dropped,
        and its alias "TV" was unknown."""
        backend = self._backend({"6": "TV"})
        backend._data.cloud_coordinator.regions = [
            {"id": "1", "name": "", "pmap_id": "M"},
            {"id": "6", "name": "Living Room", "pmap_id": "M"},
        ]
        backend._config_entry.options["smart_zone_data"] = {
            "1": {"name": "Living Room", "pmap_id": "M"},
        }
        rooms = await backend.available_rooms()

        assert (rooms["Living Room"], rooms["TV"]) == ("1", "6")

    @pytest.mark.asyncio
    async def test_a_name_given_on_another_map_keeps_that_map(self):
        """Region 5 is "Bar" on the upstairs map U (named here) and "Hall"
        on the active map M. Since the active map's names come first, the
        bare id 5 is M's, and "Bar" cleaned the Hall downstairs (review,
        S4)."""
        backend = self._backend({})
        backend._config_entry.options["smart_zone_data"] = {
            "5": {"name": "Bar", "pmap_id": "U"},
        }
        rooms = await backend.available_rooms()

        assert (rooms["Hall"], rooms["Bar"]) == ("5", "U/5")
        assert backend._pmap_by_region["5"] == "M"

    @pytest.mark.asyncio
    async def test_an_alias_does_not_take_another_rooms_name(self):
        rooms = await self._backend({"3": "Hall"}).available_rooms()

        assert rooms["Hall"] == "5"

    @pytest.mark.asyncio
    async def test_an_alias_for_an_unknown_region_adds_nothing(self):
        """An alias names a room; it does not make one reachable."""
        rooms = await self._backend({"99": "Attic", "5": ""}).available_rooms()

        assert "Attic" not in rooms
        assert set(rooms) == {"Kitchen", "Hall"}


class TestClassicZonesGoOutAsZones:
    """@Hardy-196 (i7+): `clean_zone` could not work on a Classic robot.
    The service sent `zid_<id>`; Classic `clean_rooms` looked that up as
    a room, found no map for it, and would have sent it as a room."""

    def _backend(self):
        from unittest.mock import AsyncMock, MagicMock

        from custom_components.roomba_plus.room_cleaning import ClassicRoomCleaning

        data = MagicMock()
        data.roomba = robot_mock()
        data.has_cloud = True
        data.cloud_coordinator = MagicMock(
            data={"x": 1},
            regions=[{"id": "3", "name": "Küche", "pmap_id": "MAP-1"}],
            zones=[{"id": "21", "name": "Esstisch", "pmap_id": "MAP-1"}],
            regions_by_pmap={},
            active_pmap_id="MAP-1",
        )
        data.roomba_reported_state = MagicMock(
            return_value={"lastCommand": {"pmap_id": "MAP-1", "user_pmapv_id": "V1"}}
        )
        backend = ClassicRoomCleaning(data, MagicMock(), MagicMock())
        backend._config_entry.options = {}
        backend._hass.async_add_executor_job = AsyncMock()
        return backend

    async def _sent(self, backend, ids):
        from unittest.mock import patch

        with patch.object(backend, "_raise_if_map_updating"):
            await backend.clean_rooms(ids)
        return backend._data.roomba.send_command.await_args.args[1]

    @pytest.mark.asyncio
    async def test_a_zone_goes_out_bare_typed_zid_without_a_map_version(self):
        params = await self._sent(self._backend(), ["zid_21"])

        assert params["pmap_id"] == "MAP-1"
        assert [(r["region_id"], r["type"]) for r in params["regions"]] == [("21", "zid")]
        assert "user_pmapv_id" not in params, "error 224 on a zone-only command"

    @pytest.mark.asyncio
    async def test_mixed_rooms_and_zones_keep_the_version(self):
        params = await self._sent(self._backend(), ["3", "zid_21"])

        assert [(r["region_id"], r["type"]) for r in params["regions"]] == [
            ("3", "rid"), ("21", "zid"),
        ]
        assert "user_pmapv_id" in params

    @pytest.mark.asyncio
    async def test_it_reads_the_room_list_itself(self):
        """`clean_zone` has no reason to read the room list first."""
        backend = self._backend()
        assert backend._pmap_by_region == {}

        await self._sent(backend, ["zid_21"])

        assert backend._data.roomba.send_command.await_count == 1


class TestTheSameRoomOnTwoMaps:
    """Two saved maps of the same floor: a re-mapped home keeps the old
    map, and both have a "Hallway" numbered 1.

    While the robot names its map (`lastCommand.pmap_id`), only that
    map is offered. A dock, a stop or a whole-home start leaves the last
    command without one, every map is offered, and the other map's
    `<map>/1` followed the active map's `1` under the same name. The
    branch that gives a stored bare id its zone type compared `rid`
    with the bare id, and a map-qualified id differs from it as well:
    `clean_room: Hallway` went out with the other map's `pmap_id`, and
    the robot cleaned whatever that map calls room 1.
    """

    @staticmethod
    def _backend(last_command):
        from custom_components.roomba_plus.room_cleaning import (
            ClassicRoomCleaning,
        )

        cloud = MagicMock()
        cloud.data = {"pmaps": []}
        cloud.active_pmap_id = "MAP-A"
        cloud.regions = [
            {"id": "0", "name": "Kitchen", "pmap_id": "MAP-A"},
            {"id": "1", "name": "Hallway", "pmap_id": "MAP-A"},
        ]
        cloud.zones = []
        cloud.regions_by_pmap = {
            "MAP-A": {"0": "Kitchen", "1": "Hallway"},
            "MAP-B": {"0": "Kitchen", "1": "Hallway", "2": "Office"},
        }
        data = MagicMock()
        data.blid = "BLID1"
        data.roomba = robot_mock()
        data.cloud_coordinator = cloud
        data.roomba_reported_state = MagicMock(
            return_value={"lastCommand": last_command}
        )
        entry = SimpleNamespace(options={}, runtime_data=None)
        return ClassicRoomCleaning(data, entry, MagicMock())

    @pytest.mark.asyncio
    async def test_the_active_maps_room_keeps_its_id(self) -> None:
        backend = self._backend({"command": "dock"})

        rooms = await backend.available_rooms()

        assert rooms["Hallway"] == "1"
        assert rooms["Kitchen"] == "0"

    @pytest.mark.asyncio
    async def test_it_names_the_map_of_the_ids_without_one(self) -> None:
        """Review W5: `clean_room` needs it to take `MAP-A/1` from GET."""
        backend = self._backend({"command": "dock"})
        await backend.available_rooms()
        assert backend.bare_map == "MAP-A"

    @pytest.mark.asyncio
    async def test_a_room_only_the_other_map_has_still_carries_its_map(self) -> None:
        rooms = await self._backend({"command": "dock"}).available_rooms()

        assert rooms["Office"] == "MAP-B/2"

    @pytest.mark.asyncio
    async def test_the_command_names_the_active_map(self) -> None:
        from unittest.mock import patch

        backend = self._backend({"command": "dock"})
        rooms = await backend.available_rooms()

        with patch.object(backend, "_raise_if_map_updating"):
            await backend.clean_rooms([rooms["Hallway"]])
        params = backend._data.roomba.send_command.await_args.args[1]

        assert params["pmap_id"] == "MAP-A"
        assert [(r["region_id"], r["type"]) for r in params["regions"]] == [("1", "rid")]


class TestCommandRegionNames:
    """4.5.0: a command's regions are named on the command's own map and
    by their own type. One dict for everything named zone 21 after room
    21, and a second map's mission after the first map's rooms."""

    @staticmethod
    def _cc():
        cc = MagicMock()
        cc.active_pmap_id = "MAP_A"
        cc.region_names_by_type = {
            "MAP_A": {"rid": {"21": "Kitchen", "1": "Primary Bathroom"},
                      "zid": {"21": "Couch"}},
            "MAP_B": {"rid": {"1": "Master Bedroom", "5": "Bedroom"}, "zid": {}},
        }
        cc.regions = [{"id": "21", "name": "Kitchen"}, {"id": "1", "name": "Primary Bathroom"}]
        cc.zones = [{"id": "21", "name": "Couch"}]
        cc.regions_by_pmap = {"MAP_A": {"21": "Kitchen", "1": "Primary Bathroom"},
                              "MAP_B": {"1": "Master Bedroom", "5": "Bedroom"}}
        return cc

    def test_a_zone_is_named_as_a_zone(self):
        from custom_components.roomba_plus.room_cleaning import region_names_for_command

        names = region_names_for_command(self._cc(), [
            {"region_id": "21", "type": "zid"}, {"region_id": "21", "type": "rid"},
        ])
        assert names == ["Couch", "Kitchen"]

    def test_the_commands_map_names_its_rooms(self):
        from custom_components.roomba_plus.room_cleaning import region_names_for_command

        regions = [{"region_id": "1", "type": "rid"}, {"region_id": "5", "type": "rid"}]
        assert region_names_for_command(self._cc(), regions, "MAP_B") == [
            "Master Bedroom", "Bedroom",
        ]
        assert region_names_for_command(self._cc(), regions) == ["Primary Bathroom", "Bedroom"]

    def test_a_region_without_a_type_is_a_room_first(self):
        from custom_components.roomba_plus.room_cleaning import CommandRegionNames

        lookup = CommandRegionNames(self._cc())
        assert lookup.name({"region_id": "21"}) == "Kitchen"
        assert lookup.name({"rid": "21"}) == "Kitchen"
        assert lookup.name("21") == "Kitchen"
        assert lookup.name({"region_id": "99"}) is None
        assert lookup.name({}) is None

    def test_a_coordinator_without_typed_names_answers_as_before(self):
        from custom_components.roomba_plus.room_cleaning import region_names_for_command

        cc = self._cc()
        cc.region_names_by_type = MagicMock()   # not a dict: an older stand-in
        assert region_names_for_command(cc, [{"region_id": "1"}], "MAP_B") == ["Master Bedroom"]
        assert region_names_for_command(None, [{"region_id": "1"}]) == []


class TestA224CountsForItsOwnMap:
    """4.6.0, plan A7 (c), checked in code: a 224 counts against the version
    of the map its command went to and no other, so a failure on one map
    never makes a command to another skip a working version."""

    def test_only_the_map_of_the_failed_command(self):
        from custom_components.roomba_plus.room_cleaning import _version_that_failed

        state = {
            "cleanMissionStatus": {"error": 224},
            "lastCommand": {"pmap_id": "MAP-A", "user_pmapv_id": "V-A"},
        }
        assert _version_that_failed(state, "MAP-A") == "V-A"
        assert _version_that_failed(state, "MAP-B") is None
        state["cleanMissionStatus"]["error"] = 0
        assert _version_that_failed(state, "MAP-A") is None


@pytest.mark.asyncio
async def test_prime_select_mode_reaches_every_room(monkeypatch):
    """#254: the mode picked on the select applies to every room of a
    Prime region clean, not the first alone."""
    from custom_components.roomba_plus import room_cleaning as rc
    from custom_components.roomba_plus.models import ConnectionType, RoombaData

    robot = SimpleNamespace(send_routine_command_via_cmd_topic=AsyncMock(return_value=True))
    data = RoombaData(
        blid="0123456789ABCDEF", prime_robot=robot, prime_rest=robot,
        connection_type=ConnectionType.CLOUD_ONLY,
    )
    entry = SimpleNamespace(runtime_data=data, options={})
    backend = rc.PrimeRoomCleaning(data, entry)
    monkeypatch.setattr(backend, "_note_mission_plan", MagicMock())
    # This robot's own select: another entry's would be another robot's.
    monkeypatch.setattr(rc, "_selected_cleaning_mode", lambda asked: 2 if asked is entry else None)

    await backend.clean_rooms(["MAP-1/12", "MAP-1/13"], ordered=True)

    regions = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()["regions"]
    assert [r.get("params", {}).get("operatingMode") for r in regions] == [2, 2]


class TestSilentFailuresSayWhichRobot:
    """4.7-10: a broad except in the room path logs a debug line with the
    robot's name instead of passing in silence."""

    @pytest.mark.asyncio
    async def test_an_unreadable_map_leaves_the_others_and_says_so(self, caplog):
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        good = MagicMock()
        good.rooms_metadata = []
        good.zones_metadata = []
        robot = MagicMock()
        robot.get_active_map_versions = AsyncMock(
            return_value=[{"p2map_id": "MAP-1"}, {"p2map_id": "MAP-2"}]
        )
        robot.get_map_metadata = AsyncMock(side_effect=[RuntimeError("boom"), good])
        entry = SimpleNamespace(title="Upstairs", entry_id="e1")
        backend = PrimeRoomCleaning(MagicMock(blid="BLID", prime_robot=robot, prime_rest=robot), entry)
        caplog.set_level("DEBUG", logger="custom_components.roomba_plus.room_cleaning")
        await backend._named_regions_across_maps()
        assert robot.get_map_metadata.await_count == 2
        assert "Upstairs: Zone names: one map unreadable" in caplog.text

    def test_an_unreadable_prime_state_refuses_nothing_and_says_so(
        self, caplog, monkeypatch,
    ):
        from roombapy_prime.models import CurrentStateShadow

        from custom_components.roomba_plus.room_cleaning import raise_if_prime_start_blocked

        monkeypatch.setattr(
            CurrentStateShadow, "from_json", MagicMock(side_effect=ValueError("bad shadow")),
        )
        data = SimpleNamespace(prime_status_coordinator=SimpleNamespace(
            data={"ro-currentstate": {"cleanMissionStatus": "nonsense"}},
        ))
        caplog.set_level("DEBUG", logger="custom_components.roomba_plus.room_cleaning")
        raise_if_prime_start_blocked(data, [None], robot_name="Upstairs")
        assert "Upstairs: Prime start check: current state unreadable" in caplog.text


class TestRoomsMergedAwayAreNotOffered:
    """@tmendo (#278): after two rooms are merged in the app, the map
    document still lists both old entries; its active version has only
    the merged room. On his Roomba Mini 12 segments were offered for 11
    rooms, and a duplicate-name warning came with them."""

    @staticmethod
    def _room(room_id, name, region_type=None):
        room = MagicMock(room_id=room_id)
        room.name = name
        room.region_type = region_type
        return room

    def _backend(self, version_regions, ids=None, data=None):
        """A backend on a real PrimeRest; the client answers the version
        document with the regions `version_regions` names (an unnamed one
        has no name) and `ids` (all of them; default the named ones)."""
        from custom_components.roomba_plus.prime_rest import PrimeRest
        from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

        if data is None:
            client = MagicMock()
            client.get_active_map_versions = AsyncMock(return_value=[{"p2map_id": "MAP-1"}])
            map_data = MagicMock()
            map_data.active_p2mapv_id = "V2"
            map_data.rooms_metadata = [
                self._room("4", "Hallway"),
                self._room("5", "Entrance"),
                self._room("11", "Hallway"),
                self._room("100", "Litter", region_type="zid"),
            ]
            client.get_map_metadata = AsyncMock(return_value=map_data)
            if "return_value" in version_regions:
                names = version_regions["return_value"]
                regions = [
                    {"id": rid, **({"name": names[rid]} if rid in names else {})}
                    for rid in (ids if ids is not None else list(names))
                ]
                client.get_map_version = AsyncMock(
                    return_value={"geojson_details": {"regions": regions}})
            else:
                client.get_map_version = AsyncMock(**version_regions)
            rest = PrimeRest(client, "0123456789ABCDEF")
            data = MagicMock(blid="0123456789ABCDEF", prime_robot=MagicMock(), prime_rest=rest)
            data.prime_status_coordinator.data = {
                "ro-currentstate": {"cleanMissionStatus": {"p2mapId": "MAP-1"}}
            }
        return PrimeRoomCleaning(data), data.prime_rest._client

    @pytest.mark.asyncio
    async def test_the_room_list_has_only_rooms_of_the_active_version(self):
        backend, robot = self._backend({"return_value": {"4": "Hallway"}})

        rooms = await backend.available_rooms()

        assert rooms["Hallway"] == "MAP-1/4"
        assert "Entrance" not in rooms
        robot.get_map_version.assert_awaited_with("MAP-1", "V2")

    @pytest.mark.asyncio
    async def test_whole_home_and_the_region_lookup_leave_them_out(self):
        backend, _robot = self._backend({"return_value": {"4": "Hallway"}})

        assert await backend.whole_home_room_ids() == ["MAP-1/4"]
        regions = await backend._region_to_map()
        assert "5" not in regions and "11" not in regions
        assert regions["4"] == "MAP-1" and regions["100"] == "MAP-1"

    @pytest.mark.asyncio
    async def test_a_room_the_version_holds_without_a_name_stays(self):
        """#235 (4.8.0b4): the version's NAMES decided, and an unnamed
        region is not among them. Room 5 is in the version without a
        name; it was dropped as merged away, and a whole-home start in a
        cleaning mode left it out."""
        backend, _robot = self._backend(
            {"return_value": {"4": "Hallway"}}, ids=["4", "5"]
        )

        assert await backend.whole_home_room_ids() == ["MAP-1/4", "MAP-1/5"]

    @pytest.mark.asyncio
    async def test_zones_stay(self):
        backend, _robot = self._backend({"return_value": {"4": "Hallway"}})

        assert any(v.endswith("zid_100") or v.endswith("/100") for v in (await backend.available_rooms()).values())

    @pytest.mark.asyncio
    async def test_one_version_is_read_once(self):
        """Review 4.8.0b4 (F2, F3): the names and the ids are two views
        of one document, and a backend is built anew for each listing;
        the document is read once for the robot, not once per view and
        listing."""
        backend, client = self._backend({"return_value": {"4": "Hallway"}})

        await backend.available_rooms()
        await backend.whole_home_room_ids()
        await backend._region_to_map()
        await backend.get_segments()
        again, _ = self._backend({}, data=backend._data)
        await again.available_rooms()

        assert client.get_map_version.await_count == 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "version_regions", [{"return_value": {}}, {"side_effect": RuntimeError("boom")}]
    )
    async def test_an_unreadable_version_leaves_the_metadata_alone(self, version_regions):
        backend, _robot = self._backend(version_regions)

        assert await backend.whole_home_room_ids() == ["MAP-1/4", "MAP-1/5", "MAP-1/11"]


@pytest.mark.asyncio
async def test_prime_zones_by_name_needs_no_segment_type(monkeypatch):
    """4.8-17: `clean_room` reads zones on every supported Home Assistant,
    not only on those with `vacuum.Segment` (2026.3 and later). The
    Prime segment list falls back to a stand-in type there."""
    import homeassistant.components.vacuum as vacuum_mod

    from custom_components.roomba_plus import room_cleaning as rc
    from custom_components.roomba_plus.models import ConnectionType, RoombaData

    monkeypatch.delattr(vacuum_mod, "Segment", raising=False)
    kitchen = MagicMock(room_id="12", region_type="rid")
    kitchen.name = "Kitchen"
    robot = MagicMock()
    robot.get_active_map_versions = AsyncMock(return_value=[{"p2map_id": "MAP-1"}])
    robot.get_map_metadata = AsyncMock(
        return_value=MagicMock(rooms_metadata=[kitchen], zones_metadata=[])
    )
    robot.get_map_region_names = AsyncMock(return_value={})
    data = RoombaData(
        blid="0123456789ABCDEF", prime_robot=robot, prime_rest=robot,
        connection_type=ConnectionType.CLOUD_ONLY,
    )
    data.prime_room_names = {"12": "Kitchen", "100": "Foyer Zone"}
    data.prime_room_map_ids = {"100": "MAP-1"}
    backend = rc.PrimeRoomCleaning(data, SimpleNamespace(runtime_data=data, options={}))

    assert await backend.zones_by_name() == {"Foyer Zone": "MAP-1/zid_100"}


class TestARoomCleanFromTheActionToTheRobot:
    """`roomba_plus.clean_room` from the action to the robot and back, with
    nothing replaced in between: the action, the room lookup on the map
    the fake cloud serves, the command, roombapy's JSON and region check,
    the robot's answer and the mission it opens. The tests of the payload
    builder replace `send_command`; this is the seam they cannot see."""

    BLID = "0123456789ABCDEF"
    MAP = "D8MepS5KRD6DTWlG-g5IEw"
    VERSION = "251229T165154"

    async def _set_up(self, hass, monkeypatch, aioclient_mock, *, without=()):
        from tests.fake_classic_robot import FakeClassicRobot
        from tests.fake_irobot_cloud import i3plus_cloud, idle_on_the_i3plus_map
        from tests.replay import Replay

        cloud = i3plus_cloud()
        cloud.install(aioclient_mock)
        state = idle_on_the_i3plus_map()
        for key in without:
            state.pop(key, None)
        robot = FakeClassicRobot(self.BLID)
        replay = Replay(hass, monkeypatch, blid=self.BLID)
        entry = await replay.setup(state, cloud=cloud, robot=robot)
        return replay, entry, robot, cloud

    @pytest.mark.asyncio
    async def test_the_robot_s_own_pass_settings_reach_the_room_command(
        self, hass, monkeypatch, aioclient_mock, enable_custom_integrations,
    ):
        """Without a pass count in the action, a room is cleaned as the
        robot is set: `twoPass` and `noAutoPasses` from its state go into
        each region. The builder's tests hand it these values; only here
        is it seen that clean_rooms reads them (mutmut, room_cleaning)."""
        replay, entry, robot, cloud = await self._set_up(hass, monkeypatch, aioclient_mock)
        try:
            await replay.at(1, {"twoPass": True, "noAutoPasses": True})
            before = len(robot.commands)
            await hass.services.async_call(
                "roomba_plus", "clean_room",
                {"entity_id": replay.vacuum_entity_id, "room_name": "Kuchnia"},
                blocking=True,
            )
            await hass.async_block_till_done()
            (command,) = robot.commands[before:]
            (region,) = command["regions"]
            assert region["params"] == {"noAutoPasses": True, "twoPass": True}
            # Our side of the wire, for diagnostics: what went out.
            sent = entry.runtime_data.sent_commands[-1]
            assert sent["verb"] == "start (regions)"
            assert "4" in str(sent["payload"]) and self.MAP[:12] in str(sent["payload"])
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    async def test_a_robot_that_reports_no_pass_settings_gets_single_passes(
        self, hass, monkeypatch, aioclient_mock, enable_custom_integrations,
    ):
        replay, entry, robot, cloud = await self._set_up(
            hass, monkeypatch, aioclient_mock, without=("twoPass", "noAutoPasses"))
        try:
            before = len(robot.commands)
            await hass.services.async_call(
                "roomba_plus", "clean_room",
                {"entity_id": replay.vacuum_entity_id, "room_name": "Kuchnia"},
                blocking=True,
            )
            await hass.async_block_till_done()
            (command,) = robot.commands[before:]
            assert command["regions"][0]["params"] == {"noAutoPasses": False, "twoPass": False}
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("fields", "top", "params"), [
        ({"ordered": False}, {"ordered": 0}, {}),
        ({}, {"ordered": 1}, {}),
        ({"cleaning_mode": "vacuum"}, {"ordered": 1}, {"operatingMode": 2}),
        ({"two_pass": True}, {"ordered": 1}, {"twoPass": True}),
        ({"smart_scrub": True}, {"ordered": 1}, {"swScrub": 1}),
        ({"pad_wetness": "2"}, {"ordered": 1}, {"padWetness": {"disposable": 2, "reusable": 2}}),
    ])
    async def test_each_field_of_the_action_reaches_the_robot(
        self, hass, monkeypatch, aioclient_mock, enable_custom_integrations,
        fields, top, params,
    ):
        """What the action names goes into the command, the rest as the
        robot is set (mutmut, room_cleaning: `ordered` and the per-room
        options could be dropped in clean_rooms and no test noticed)."""
        replay, entry, robot, cloud = await self._set_up(hass, monkeypatch, aioclient_mock)
        try:
            before = len(robot.commands)
            await hass.services.async_call(
                "roomba_plus", "clean_room",
                {"entity_id": replay.vacuum_entity_id, "room_name": "Kuchnia", **fields},
                blocking=True,
            )
            await hass.async_block_till_done()
            (command,) = robot.commands[before:]
            assert {k: command[k] for k in top} == top
            # The recording's robot: noAutoPasses on, twoPass off.
            assert command["regions"][0]["params"] == {
                "noAutoPasses": True, "twoPass": False, **params}
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    async def test_the_mode_on_the_select_goes_with_a_room_clean(
        self, hass, monkeypatch, aioclient_mock, enable_custom_integrations,
    ):
        """Without a mode in the action, the one the cleaning-mode select
        shows goes out. The i3+ has no such select, so its reading is
        stood in for; the reading has its own tests below."""
        from custom_components.roomba_plus import room_cleaning as rc

        replay, entry, robot, cloud = await self._set_up(hass, monkeypatch, aioclient_mock)
        # This robot's own select: another entry's would be another robot's.
        monkeypatch.setattr(
            rc, "_selected_cleaning_mode", lambda asked: 4 if asked is entry else None)
        try:
            before = len(robot.commands)
            await hass.services.async_call(
                "roomba_plus", "clean_room",
                {"entity_id": replay.vacuum_entity_id, "room_name": "Kuchnia"},
                blocking=True,
            )
            await hass.async_block_till_done()
            (command,) = robot.commands[before:]
            assert command["regions"][0]["params"]["operatingMode"] == 4
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    async def test_a_robot_updating_its_map_is_not_sent_rooms(
        self, hass, monkeypatch, aioclient_mock, enable_custom_integrations,
    ):
        """notReady 67 on a Classic robot: the action fails with the
        reason and nothing reaches the robot."""
        from homeassistant.exceptions import ServiceValidationError
        from custom_components.roomba_plus.const import MAP_UPDATING_NOT_READY

        replay, entry, robot, cloud = await self._set_up(hass, monkeypatch, aioclient_mock)
        try:
            idle = entry.runtime_data.roomba_reported_state()["cleanMissionStatus"]
            assert idle.get("notReady") != MAP_UPDATING_NOT_READY
            status = {**idle, "notReady": MAP_UPDATING_NOT_READY}
            await replay.at(1, {"cleanMissionStatus": status})
            before = len(robot.commands)
            with pytest.raises(ServiceValidationError) as err:
                await hass.services.async_call(
                    "roomba_plus", "clean_room",
                    {"entity_id": replay.vacuum_entity_id, "room_name": "Kuchnia"},
                    blocking=True,
                )
            assert err.value.translation_key == "map_updating"
            assert robot.commands[before:] == []
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    async def test_an_area_clean_reaches_the_robot_in_order_on_its_map(
        self, hass, monkeypatch, aioclient_mock, enable_custom_integrations,
    ):
        """clean_segments, the Classic side of HA's Clean Area: the
        segment's map and room, in the given order, with the map's
        version and the mode the select shows for this robot, and a
        diagnostic record of what went out (mutmut, room_cleaning: none
        of these was checked on this path)."""
        from custom_components.roomba_plus import room_cleaning as rc

        replay, entry, robot, cloud = await self._set_up(hass, monkeypatch, aioclient_mock)
        monkeypatch.setattr(
            rc, "_selected_cleaning_mode", lambda asked: 2 if asked is entry else None)
        try:
            backend = rc.async_get_room_cleaning_backend(entry, hass)
            before = len(robot.commands)
            await backend.clean_segments([f"{self.MAP}_4", f"{self.MAP}_1"])
            (command,) = robot.commands[before:]
            assert (command["ordered"], command["pmap_id"], command["user_pmapv_id"]) == (
                1, self.MAP, self.VERSION)
            assert [(r["region_id"], r["type"], r["params"]["operatingMode"])
                    for r in command["regions"]] == [("4", "rid", 2), ("1", "rid", 2)]
            sent = entry.runtime_data.sent_commands[-1]
            assert sent["verb"] == "start (regions)"
            assert self.MAP[:12] in str(sent["payload"])
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    async def test_an_area_clean_goes_when_the_account_lists_no_rooms(
        self, hass, monkeypatch, aioclient_mock, enable_custom_integrations,
    ):
        """With no rooms in the account's copy of the map there is
        nothing to call stale: the room goes as the segment names it,
        rather than being dropped as unknown (mutmut, room_cleaning)."""
        from tests.fake_classic_robot import FakeClassicRobot
        from tests.fake_irobot_cloud import (
            FakeIRobotCloud, I3PLUS_BLID, idle_on_the_i3plus_map, load_fixture,
        )
        from tests.replay import Replay
        from custom_components.roomba_plus import room_cleaning as rc

        pmaps = load_fixture("irobot_pmaps_i3plus.json")
        pmaps[0]["active_pmapv_details"]["regions"] = []
        cloud = FakeIRobotCloud()
        cloud.add_classic_robot(
            I3PLUS_BLID, sku="i355640", name="Robbie", pmaps=pmaps,
            missions=load_fixture("irobot_missionhistory_i3plus.json"),
            parts=load_fixture("irobot_parts_i3plus.json"),
        )
        cloud.install(aioclient_mock)
        robot = FakeClassicRobot(self.BLID)
        replay = Replay(hass, monkeypatch, blid=self.BLID)
        entry = await replay.setup(idle_on_the_i3plus_map(), cloud=cloud, robot=robot)
        try:
            backend = rc.async_get_room_cleaning_backend(entry, hass)
            assert backend is not None
            before = len(robot.commands)
            await backend.clean_segments([f"{self.MAP}_4"])
            (command,) = robot.commands[before:]
            assert [r["region_id"] for r in command["regions"]] == ["4"]
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("last_map", "garage"), [
        ("D8MepS5KRD6DTWlG-g5IEw", None),
        (None, "OTHERMAP0000000000000A/9"),
    ])
    async def test_the_rooms_offered_are_the_ones_the_robot_can_reach(
        self, hass, monkeypatch, aioclient_mock, enable_custom_integrations,
        last_map, garage,
    ):
        """A second, older map with a Garage: a robot last sent to the
        i3+ map is offered that map's rooms only, in the room list and
        as Clean Area segments; a robot that has never said which map it
        is on is offered both (@Thonno's father's house). The rule had
        tests of its own and a check that all four offering methods
        call it, but nothing showed that it reaches them (mutmut,
        room_cleaning: the rule could be asked about no robot at all)."""
        import copy
        from dataclasses import dataclass

        import homeassistant.components.vacuum as vacuum_mod

        from tests.fake_classic_robot import FakeClassicRobot
        from tests.fake_irobot_cloud import (
            FakeIRobotCloud, I3PLUS_BLID, idle_on_the_i3plus_map, load_fixture,
        )
        from tests.replay import Replay
        from custom_components.roomba_plus import room_cleaning as rc

        @dataclass
        class Segment:  # vacuum.Segment arrives in 2026.3
            id: str
            name: str
            group: str | None = None

        monkeypatch.setattr(vacuum_mod, "Segment", Segment, raising=False)
        pmaps = load_fixture("irobot_pmaps_i3plus.json")
        older = copy.deepcopy(pmaps[0])
        older["pmap_id"] = "OTHERMAP0000000000000A"
        older["active_pmapv_details"]["active_pmapv"]["pmap_id"] = older["pmap_id"]
        older["user_pmapv_id"] = older["active_pmapv_id"] = "200101T000000"
        older["active_pmapv_details"]["regions"] = [
            {**older["active_pmapv_details"]["regions"][0], "id": "9", "name": "Garage"}]
        cloud = FakeIRobotCloud()
        cloud.add_classic_robot(
            I3PLUS_BLID, sku="i355640", name="Robbie", pmaps=[*pmaps, older],
            missions=load_fixture("irobot_missionhistory_i3plus.json"),
            parts=load_fixture("irobot_parts_i3plus.json"),
        )
        cloud.install(aioclient_mock)
        state = idle_on_the_i3plus_map()
        state["lastCommand"] = {**state["lastCommand"], "pmap_id": last_map}
        robot = FakeClassicRobot(self.BLID)
        replay = Replay(hass, monkeypatch, blid=self.BLID)
        # A name given to the Garage under Zone management goes with it.
        entry = await replay.setup(state, cloud=cloud, robot=robot,
                                   options={"smart_zone_aliases": {"9": "Workshop"}})
        try:
            backend = rc.async_get_room_cleaning_backend(entry, hass)
            rooms = await backend.available_rooms()
            segments = {s.name: s.id for s in await backend.get_segments()}
            assert rooms.get("Garage") == garage
            assert rooms.get("Workshop") == garage
            assert segments.get("Garage") == (garage and garage.replace("/", "_"))
            assert rooms["Kuchnia"] == "4" and segments["Kuchnia"] == f"{self.MAP}_4"
        finally:
            await replay.unload()

    async def _with_a_zone_numbered_like_the_kitchen(self, hass, monkeypatch, aioclient_mock):
        """The i3+ map with a zone `4` beside room `4` (Kuchnia), as on
        @FJSoninC's j7+, where the zone took the room's place, and a zone
        `9` with no room of its number. No capture of that map has
        zones, so this test adds them itself."""
        from tests.fake_classic_robot import FakeClassicRobot
        from tests.fake_irobot_cloud import (
            FakeIRobotCloud, I3PLUS_BLID, idle_on_the_i3plus_map, load_fixture,
        )
        from tests.replay import Replay

        pmaps = load_fixture("irobot_pmaps_i3plus.json")
        pmaps[0]["active_pmapv_details"]["zones"] = [
            {"id": "4", "name": "Rug"}, {"id": "9", "name": "Doormat"}]
        cloud = FakeIRobotCloud()
        cloud.add_classic_robot(
            I3PLUS_BLID, sku="i355640", name="Robbie", pmaps=pmaps,
            missions=load_fixture("irobot_missionhistory_i3plus.json"),
            parts=load_fixture("irobot_parts_i3plus.json"),
        )
        cloud.install(aioclient_mock)
        robot = FakeClassicRobot(self.BLID)
        replay = Replay(hass, monkeypatch, blid=self.BLID)
        entry = await replay.setup(idle_on_the_i3plus_map(), cloud=cloud, robot=robot)
        return replay, entry, robot

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("name", "kind", "version"), [
        ("Kuchnia", "rid", True), ("Rug", "zid", False),
    ])
    async def test_a_room_and_a_zone_of_one_number_each_go_as_themselves(
        self, hass, monkeypatch, aioclient_mock, enable_custom_integrations,
        name, kind, version,
    ):
        """By name, each goes with its own type, and a zones-only start
        without the map version, as the app sends it."""
        replay, entry, robot = await self._with_a_zone_numbered_like_the_kitchen(
            hass, monkeypatch, aioclient_mock)
        try:
            before = len(robot.commands)
            await hass.services.async_call(
                "roomba_plus", "clean_room",
                {"entity_id": replay.vacuum_entity_id, "room_name": name},
                blocking=True,
            )
            await hass.async_block_till_done()
            (command,) = robot.commands[before:]
            assert [(r["region_id"], r["type"]) for r in command["regions"]] == [("4", kind)]
            assert ("user_pmapv_id" in command) is version
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    async def test_a_bare_id_is_a_room_where_a_zone_shares_its_number(
        self, hass, monkeypatch, aioclient_mock, enable_custom_integrations,
    ):
        """A caller with a bare id gets the room, not the zone of the
        same number: rooms are learned first and the zone does not
        overwrite one (@FJSoninC). A bare id of a zone alone is a zone."""
        from custom_components.roomba_plus.room_cleaning import (
            async_get_room_cleaning_backend,
        )

        replay, entry, robot = await self._with_a_zone_numbered_like_the_kitchen(
            hass, monkeypatch, aioclient_mock)
        try:
            backend = async_get_room_cleaning_backend(entry, hass)
            await backend.available_rooms()
            before = len(robot.commands)
            await backend.clean_rooms(["4", "9"])
            (command,) = robot.commands[before:]
            assert [(r["region_id"], r["type"]) for r in command["regions"]] == [
                ("4", "rid"), ("9", "zid")]
        finally:
            await replay.unload()

    @pytest.mark.asyncio
    async def test_the_kitchen_reaches_the_robot_and_opens_a_mission(
        self, hass, monkeypatch, aioclient_mock, enable_custom_integrations,
    ):
        replay, entry, robot, cloud = await self._set_up(hass, monkeypatch, aioclient_mock)
        started = []
        hass.bus.async_listen("roomba_plus_mission_started", lambda e: started.append(e.data))
        try:
            before = len(robot.commands)
            await hass.services.async_call(
                "roomba_plus", "clean_room",
                {"entity_id": replay.vacuum_entity_id, "room_name": "Kuchnia"},
                blocking=True,
            )
            await hass.async_block_till_done()
            (command,) = robot.commands[before:]
            assert command["command"] == "start"
            assert command["pmap_id"] == self.MAP
            assert [r["region_id"] for r in command["regions"]] == ["4"]
            assert command["user_pmapv_id"] == self.VERSION
            # The robot's answer is followed as one mission, started here.
            (mission,) = started
            assert mission["initiator"] == "localApp"
            assert mission["scope"] == "rooms"
            assert mission["rooms"] == ["Kuchnia"]
            assert mission["mission_number"] == 811  # the recording's 810, plus one
            assert cloud.unanswered in ([], [f"GET https://auth.irobot.example/v1/{self.BLID}/pmaps/{self.MAP}/versions/{self.VERSION}/umf?activeDetails=2"])
        finally:
            await replay.unload()


# ── Properties (Hypothesis; "ci" 200 examples, "nightly" 20 000) ────────

import json  # noqa: E402

from hypothesis import given, strategies as st  # noqa: E402

_MAPS = ("MAP-A", "MAP-B")
#: Few versions, so that sources often agree and a failed one is often
#: also offered elsewhere: the cases the resolver exists for.
_VERSIONS = ("250101T000000", "251229T165154", "261028T182112", "260601T120000")
_cmd = st.fixed_dictionaries({
    "pmap_id": st.sampled_from(_MAPS),
    "user_pmapv_id": st.sampled_from(_VERSIONS + ("",)),
})


@st.composite
def _robot_state(draw):
    """A robot's state as the resolver reads it, each part optional."""
    state = {}
    if draw(st.booleans()):
        state["lastCommand"] = draw(_cmd)
    if draw(st.booleans()):
        state["cleanMissionStatus"] = {"error": draw(st.sampled_from((0, 15, 224)))}
    if draw(st.booleans()):
        state["cleanSchedule2"] = draw(st.lists(st.fixed_dictionaries({"cmd": _cmd}), max_size=3))
    if draw(st.booleans()):
        state["pmaps"] = draw(st.lists(
            st.dictionaries(st.sampled_from(_MAPS), st.sampled_from(_VERSIONS), max_size=1),
            max_size=2))
    return state


@st.composite
def _cloud(draw):
    """Cloud data as the coordinator keeps it, or none."""
    if draw(st.booleans()):
        return None
    pmap = st.fixed_dictionaries({
        "pmap_id": st.sampled_from(_MAPS),
        "active_pmapv_id": st.sampled_from(_VERSIONS),
        "user_pmapv_id": st.sampled_from(_VERSIONS),
    })
    favorite = st.fixed_dictionaries({"commanddefs": st.lists(_cmd, max_size=2)})
    return {
        "pmaps": draw(st.lists(pmap, max_size=2)),
        "favorites": draw(st.lists(favorite, max_size=2)),
    }


def _offered(state, cloud) -> set[str]:
    """Every version the inputs carry anywhere."""
    found = set(_VERSIONS) & set(json.dumps([state, cloud]).replace('"', " ").split())
    return found


# resolve_user_pmapv_id over every combination of the sources it
# reads, not only the reported ones.
@given(state=_robot_state(), cloud=_cloud(), pmap_id=st.sampled_from(_MAPS))
def test_it_answers_a_version_it_was_given_or_none(state, cloud, pmap_id):
    version = rc.resolve_user_pmapv_id(state, cloud, pmap_id)

    assert version is None or version in _offered(state, cloud)

@given(state=_robot_state(), cloud=_cloud(), pmap_id=st.sampled_from(_MAPS))
def test_it_never_resends_the_version_that_failed_with_224(state, cloud, pmap_id):
    last = state.get("lastCommand") or {}
    failed = (
        last.get("user_pmapv_id")
        if (state.get("cleanMissionStatus") or {}).get("error") == 224
        and last.get("pmap_id") == pmap_id else None
    )

    version = rc.resolve_user_pmapv_id(state, cloud, pmap_id)

    assert not failed or version != failed

@given(state=_robot_state(), cloud=_cloud(), pmap_id=st.sampled_from(_MAPS))
def test_the_app_s_newest_stored_version_wins_unless_it_failed(state, cloud, pmap_id):
    """Unless the map has a newer version that the user made, and the
    newest stored one is a schedule's (4.9.3)."""
    schedules = [
        entry["cmd"]["user_pmapv_id"] for entry in state.get("cleanSchedule2") or []
        if entry["cmd"]["pmap_id"] == pmap_id and entry["cmd"]["user_pmapv_id"]
    ]
    favorites = [
        cmd["user_pmapv_id"] for fav in (cloud or {}).get("favorites") or []
        for cmd in fav["commanddefs"]
        if cmd["pmap_id"] == pmap_id and cmd["user_pmapv_id"]
    ]
    stored = schedules + favorites
    record = next((p for p in (cloud or {}).get("pmaps") or [] if p["pmap_id"] == pmap_id), {})
    # A version of unknown origin does not count.
    edited = [v for v in (record.get("user_pmapv_id"),) if v and v == record["active_pmapv_id"]]
    last = state.get("lastCommand") or {}
    failed_224 = (state.get("cleanMissionStatus") or {}).get("error") == 224 \
        and last.get("pmap_id") == pmap_id and last.get("user_pmapv_id")

    version = rc.resolve_user_pmapv_id(state, cloud, pmap_id)

    if stored and not (failed_224 and max(stored) == last["user_pmapv_id"]):
        if max(stored) in favorites or not edited or edited[0] <= max(stored):
            assert version == max(stored)
        elif edited[0] != (failed_224 or None):
            assert version == edited[0]

@given(state=_robot_state(), cloud=_cloud())
def test_no_map_no_version(state, cloud):
    assert rc.resolve_user_pmapv_id(state, cloud, None) is None


class TestTwoFloorsAndTwinRooms:
    """#321 (@arielgr): two maps that share region ids, and two rooms of
    one name."""

    FIRST = {"10": "Kitchen", "11": "Living Room", "12": "Bathroom", "13": "Bathroom"}
    SECOND = {"10": "Master Bedroom", "11": "Living Room", "13": "Master Bathroom"}

    def _backend(self, monkeypatch, *, selected, unnamed=(), learned=True):
        import dataclasses

        import homeassistant.components.vacuum as vacuum_mod

        from custom_components.roomba_plus import room_cleaning as rc
        from custom_components.roomba_plus.models import ConnectionType, RoombaData

        @dataclasses.dataclass
        class Segment:  # vacuum.Segment arrives in 2026.3
            id: str
            name: str
            group: str | None = None

        monkeypatch.setattr(vacuum_mod, "Segment", Segment, raising=False)
        maps = {"MAP-1": self.FIRST, "MAP-2": self.SECOND}
        robot = SimpleNamespace(
            get_active_map_versions=AsyncMock(return_value=[{"p2map_id": m} for m in maps]),
            get_map_metadata=AsyncMock(side_effect=lambda m: SimpleNamespace(
                active_p2mapv_id="V1", rooms_metadata=[
                    SimpleNamespace(room_id=rid, region_type="rid",
                                    name=None if (m, rid) in unnamed else name)
                    for rid, name in maps[m].items()])),
            get_map_region_names=AsyncMock(side_effect=lambda m, _v: maps[m]),
            get_map_region_ids=AsyncMock(side_effect=lambda m, _v: list(maps[m])),
            send_routine_command_via_cmd_topic=AsyncMock(return_value=True),
        )
        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=robot, prime_rest=robot,
            connection_type=ConnectionType.CLOUD_ONLY,
        )
        data.prime_selected_map_id = selected
        # The flat view as 4.9.0 had it: the second floor read last.
        data.prime_room_names = {**self.FIRST, **self.SECOND}
        data.prime_room_map_ids = dict.fromkeys(self.FIRST, "MAP-1")
        if learned:
            data.prime_room_names_by_map = maps
            data.prime_room_names = {**self.SECOND, **self.FIRST}
        entry = SimpleNamespace(runtime_data=data, options={}, entry_id="E", title="R")
        return rc.PrimeRoomCleaning(data, entry), robot

    async def test_a_room_the_metadata_does_not_name_takes_its_own_maps_name(self, monkeypatch):
        backend, _robot = self._backend(
            monkeypatch, selected="MAP-2", unnamed={("MAP-2", "10"), ("MAP-2", "13")})
        assert await backend.available_rooms() == {
            "Master Bedroom": "MAP-2/10", "Living Room": "MAP-2/11",
            "Master Bathroom": "MAP-2/13"}

    @pytest.mark.parametrize("learned", [True, False])
    async def test_two_rooms_of_one_name_are_two_rooms(self, monkeypatch, learned):
        """The second was listed as a zone and sent as one."""
        backend, robot = self._backend(monkeypatch, selected="MAP-1", learned=learned)
        assert {(s.id, s.name, s.group) for s in await backend.get_segments()} == {
            ("rid_MAP-1/10", "Kitchen", "Room"),
            ("rid_MAP-1/11", "Living Room", "Room"),
            ("rid_MAP-1/12", "Bathroom", "Room"),
            ("rid_MAP-1/13", "Bathroom (13)", "Room"),
        }
        await backend.clean_segments(["rid_MAP-1/13"])
        sent = robot.send_routine_command_via_cmd_topic.await_args.args[0].to_json()
        assert [(r["region_id"], r["type"]) for r in sent["regions"]] == [("13", "rid")]

    async def test_with_no_map_chosen_every_floors_room_is_listed_once(self, monkeypatch):
        backend, _robot = self._backend(monkeypatch, selected=None)
        segments = await backend.get_segments()
        assert sorted(s.id for s in segments) == sorted(
            f"rid_{m}/{rid}" for m, names in (("MAP-1", self.FIRST), ("MAP-2", self.SECOND))
            for rid in names)
        assert {s.group for s in segments} == {"Room"}
        # The room whose name the other floor has is found by its id.
        assert await backend.zones_by_name() == {"MAP-2/11": "MAP-2/11"}

    async def test_the_same_twin_on_both_floors_is_listed_twice(self, monkeypatch):
        """Both are "Bathroom (13)": the second floor's was left out."""
        monkeypatch.setattr(self, "SECOND", self.FIRST)
        backend, _robot = self._backend(monkeypatch, selected=None)
        assert {"rid_MAP-1/13", "rid_MAP-2/13"} <= {s.id for s in await backend.get_segments()}
        assert "MAP-2/13" in await backend.zones_by_name()

    @pytest.mark.parametrize("known", [True, False])
    async def test_without_metadata_only_this_maps_names_count(self, monkeypatch, known):
        """Review of 4.9.1b8: a deleted map's "Kitchen" cleaned room 10
        of the new one."""
        backend, robot = self._backend(monkeypatch, selected=None)
        robot.get_active_map_versions.return_value = [{"p2map_id": "MAP-2"}]
        robot.get_map_metadata.side_effect = None
        robot.get_map_metadata.return_value = SimpleNamespace(
            active_p2mapv_id="V1", rooms_metadata=[])
        backend._data.prime_room_names = dict(self.FIRST)
        backend._data.prime_room_names_by_map = {
            "MAP-1": self.FIRST, **({"MAP-2": self.SECOND} if known else {})}
        rooms = await backend.available_rooms()
        assert rooms.get("Master Bedroom") == ("MAP-2/10" if known else None)
        assert "Kitchen" not in rooms

    async def test_the_plan_names_the_rooms_of_the_map_cleaned(self, monkeypatch):
        backend, _robot = self._backend(monkeypatch, selected="MAP-2")
        backend._data.hass_ref = hass_mock()
        backend._data.mission_timer_store = store = MagicMock()
        await backend.clean_rooms(["MAP-2/10", "MAP-2/13"])
        assert store.set_mission_plan.call_args.args[1] == ["Master Bedroom", "Master Bathroom"]


class TestClassicRoomsOfTheOtherMap:
    """4.9.1 (I39): the other map's rooms can be named by `<map>/<id>`."""

    @staticmethod
    def _backend():
        backend = TestTheSameRoomOnTwoMaps._backend({"command": "dock"})
        backend._cloud.region_names_by_type = {
            "MAP-A": {"rid": {"0": "Kitchen", "1": "Hallway"}, "zid": {}},
            "MAP-B": {"rid": {"0": "Kitchen", "1": "Hallway"}, "zid": {"2": "Office"}},
        }
        return backend

    async def test_a_room_whose_name_the_active_map_has_is_listed_by_its_id(self):
        backend = self._backend()
        rooms = await backend.available_rooms()
        assert (rooms["Kitchen"], rooms["Hallway"]) == ("0", "1")
        assert await backend.zones_by_name() == {
            "MAP-B/0": "MAP-B/0", "MAP-B/1": "MAP-B/1"}

    async def test_a_zone_there_is_sent_as_a_zone(self):
        """It went out as the room of its number."""
        assert (await self._backend().available_rooms())["Office"] == "MAP-B/zid_2"

    async def test_a_zone_there_with_a_rooms_number_is_listed(self):
        """The folded list has one name per number: the room's."""
        backend = self._backend()
        backend._cloud.region_names_by_type["MAP-B"]["zid"] = {"1": "Rug"}
        rooms = await backend.available_rooms()
        assert (rooms["Rug"], rooms["Hallway"]) == ("MAP-B/zid_1", "1")


async def test_a_zone_stored_for_another_map_goes_out_as_that_maps_zone() -> None:
    """4.9.1, I39: it went out as the room of its number. A number that is
    a room there too stays the room."""
    entry = MagicMock(options={"smart_zone_data": {
        "7": {"name": "Rug", "pmap_id": "MAP-B"},
        "8": {"name": "Attic", "pmap_id": "MAP-B"},
    }})
    cloud = MagicMock(
        active_pmap_id="MAP-A", regions=[], zones=[], regions_by_pmap={},
        region_names_by_type={"MAP-B": {"rid": {"8": "Attic"}, "zid": {"7": "Rug", "8": "Mat"}}},
    )
    backend = rc.ClassicRoomCleaning(MagicMock(cloud_coordinator=cloud), entry)
    rooms = await backend.available_rooms()
    assert (rooms["Rug"], rooms["Attic"]) == ("MAP-B/zid_7", "MAP-B/8")
