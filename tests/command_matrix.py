"""Every command path of the integration, driven with the same inputs.

`record_all(hass)` runs each path that builds a start or region command
through its public entry point and returns what reached the robot,
keyed `<path>/<scenario>`. `tests/fixtures/command_payloads.json` holds
what the code sent before 4.7-5 bundled the command building
(`tests/test_commands.py` compares against it).

Not a test module: it builds its objects through their constructors and
leaves the comparing to the test.
"""

from __future__ import annotations

from tests.robot_maps import rooms_of, zones_of
from tests.runtime_data import runtime_data as make_runtime_data, set_cloud
import json
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from homeassistant.helpers import entity_registry as er

from custom_components.roomba_plus.const import DOMAIN
from custom_components.roomba_plus.models import ConnectionType
from tests.clients import classic_client, prime_client

BLID = "0123456789ABCDEF"
MAP_A = "MAP-A"
MAP_B = "MAP-B"
VERSION_A = "VA-COMMITTED"
VERSION_B = "VB-COMMITTED"
SAVED_VERSION = "V-SAVED"

ROOMS_A = [
    {"id": "1", "name": "Kitchen", "pmap_id": MAP_A},
    {"id": "2", "name": "Hall", "pmap_id": MAP_A},
]
ZONES_A = [{"id": "7", "name": "Rug", "pmap_id": MAP_A, "zone_type": "clean"}]

#: Robot settings a region start may carry over.
ROBOT_SETTINGS = {
    "plain": {"twoPass": False, "noAutoPasses": False},
    "two_pass": {"twoPass": True, "noAutoPasses": True},
}
#: The cleaning-mode select: not there, or showing mop.
SELECTS = {"none": None, "mop": "mop"}
#: Where a map version can come from: the cloud, only the robot's own
#: `pmaps`, or nowhere.
VERSIONS = {"known": "cloud", "unknown": "robot", "none": "nowhere"}


def _cloud_pmaps(source: str) -> list[dict[str, Any]]:
    if source != "cloud":
        return []
    return [
        {"active_pmapv_details": {"active_pmapv": {"pmap_id": MAP_A, "pmapv_id": VERSION_A}}},
        {"active_pmapv_details": {"active_pmapv": {"pmap_id": MAP_B, "pmapv_id": VERSION_B}}},
    ]


def _plain(value: Any) -> Any:
    """JSON-safe form of what was sent: dataclasses through to_json()."""
    if hasattr(value, "to_json"):
        value = value.to_json()
    return json.loads(json.dumps(value, sort_keys=True, default=str))


class _Select:
    """The cleaning-mode select, registered as the integration registers it."""

    def __init__(self, hass: Any) -> None:
        from custom_components.roomba_plus.room_cleaning import cleaning_mode_select_unique_id

        self.hass = hass
        self.entity_id = "select.robot_cleaning_mode"
        unique = cleaning_mode_select_unique_id(BLID)
        er.async_get(hass).async_get_or_create(
            "select", DOMAIN, unique,
            suggested_object_id=self.entity_id.split(".", 1)[1],
        )

    def show(self, option: str | None) -> None:
        if option is None:
            self.hass.states.async_remove(self.entity_id)
        else:
            self.hass.states.async_set(self.entity_id, option)


# ── Classic ──────────────────────────────────────────────────────────────


def classic_entry(
    hass: Any, *, settings: str = "plain", versions: str = "known",
    state_extra: dict[str, Any] | None = None, options: dict[str, Any] | None = None,
) -> tuple[Any, Any]:
    """A Classic entry with a local robot and cloud data for two maps."""
    roomba = classic_client()
    state: dict[str, Any] = {
        **ROBOT_SETTINGS[settings],
        "cap": {"oMode": 4, "pmaps": 1},
        "pmaps": [] if VERSIONS[versions] == "nowhere" else [{MAP_A: "V-ROBOT-UNCOMMITTED"}],
        "lastCommand": {"command": "dock"},
        **(state_extra or {}),
    }
    roomba.master_state = {"state": {"reported": state}}
    cloud = SimpleNamespace(
        data={"pmaps": _cloud_pmaps(VERSIONS[versions]), "favorites": [], "mission_history": {}},
        regions=rooms_of(ROOMS_A),
        zones=zones_of(ZONES_A),
        regions_by_pmap={MAP_A: {"1": "Kitchen", "2": "Hall", "7": "Rug"}, MAP_B: {"9": "Study"}},
        region_names_by_type={MAP_A: {"rid": {"1": "Kitchen", "2": "Hall"}, "zid": {"7": "Rug"}}},
        active_pmap_id=MAP_A,
        active_user_pmapv_id=VERSION_A if VERSIONS[versions] == "cloud" else None,
        async_refresh=AsyncMock(),
    )
    data = make_runtime_data()
    data.blid = BLID
    data.roomba = roomba
    data.prime_robot = None
    data.cloud_coordinator = cloud
    set_cloud(data, True)
    data.hass_ref = hass
    data.connection_type = ConnectionType.LOCAL_PUSH
    data.roomba_reported_state = MagicMock(return_value=state)
    entry = SimpleNamespace(
        entry_id="ENTRY-CLASSIC", title="Robot", options=dict(options or {}),
        data={"blid": BLID}, runtime_data=data, unique_id=BLID,
    )
    return entry, roomba


def _classic_sent(roomba: Any) -> list[Any]:
    return [_plain([c.args[0], *(c.args[1:] or [None])]) for c in roomba.send_command.await_args_list]


async def _classic_backend_cases(hass: Any, select: _Select) -> dict[str, Any]:
    from custom_components.roomba_plus.room_cleaning import ClassicRoomCleaning

    out: dict[str, Any] = {}
    room_calls: dict[str, tuple[list[str], dict[str, Any]]] = {
        "rooms": (["1", "2"], {}),
        "rooms_unordered": (["1", "2"], {"ordered": False}),
        "zone": (["zid_7"], {}),
        "room_and_zone": (["1", "zid_7"], {}),
        "other_map": ([f"{MAP_B}/9"], {}),
        "mode_per_room": (["1", "2"], {"operating_mode": [4, None]}),
        "mode_for_all": (["1", "2"], {"operating_mode": [4]}),
        "two_pass_per_room": (["1", "2"], {"two_pass": [True, False]}),
        "scrub_and_wetness": (["1"], {"smart_scrub": [True], "pad_wetness": [2]}),
    }
    segment_calls: dict[str, list[str]] = {
        "room": [f"{MAP_A}_1"],
        "zone": [f"{MAP_A}_zid_7"],
        "room_and_zone": [f"{MAP_A}_1", f"{MAP_A}_zid_7"],
    }
    for settings in ROBOT_SETTINGS:
        for versions in VERSIONS:
            for sel, option in SELECTS.items():
                select.show(option)
                suffix = f"{settings}/{versions}/select_{sel}"
                for name, (ids, kwargs) in room_calls.items():
                    entry, roomba = classic_entry(hass, settings=settings, versions=versions)
                    backend = ClassicRoomCleaning(entry.runtime_data, entry, hass)
                    await backend.available_rooms()
                    await backend.clean_rooms(list(ids), **kwargs)
                    out[f"C1.clean_rooms/{name}/{suffix}"] = _classic_sent(roomba)
                for name, ids in segment_calls.items():
                    entry, roomba = classic_entry(hass, settings=settings, versions=versions)
                    backend = ClassicRoomCleaning(entry.runtime_data, entry, hass)
                    await backend.clean_segments(list(ids))
                    out[f"C2.clean_segments/{name}/{suffix}"] = _classic_sent(roomba)
    select.show(None)
    return out


async def _classic_button_cases(hass: Any, select: _Select, monkeypatch: Any) -> dict[str, Any]:
    from custom_components.roomba_plus import button as btn
    from custom_components.roomba_plus import favorites

    out: dict[str, Any] = {}
    saved = {
        "pmap_id": MAP_A, "user_pmapv_id": SAVED_VERSION, "ordered": 1,
        "regions": [{"region_id": "1", "type": "rid", "params": {"twoPass": True}}],
    }
    favorite = {"favorite_id": "FAV1", "name": "Kitchen", "commanddefs": [{"command": "start", **saved}]}
    for versions in VERSIONS:
        for sel, option in SELECTS.items():
            select.show(option)
            suffix = f"{versions}/select_{sel}"
            # C3: the Smart Map zone button, with a room and with a zone picked.
            for picked, (region, kind) in {"room": ("1", "rid"), "zone": ("7", "zid")}.items():
                entry, roomba = classic_entry(hass, settings="two_pass", versions=versions)
                picker = SimpleNamespace(
                    unique_id=f"roomba_plus_{BLID}_smart_zone_select", selected_region_id=region,
                    selected_region_type=kind, selected_pmap_info={"pmap_id": MAP_A},
                )
                from homeassistant.helpers import entity_platform as ep

                monkeypatch.setattr(
                    ep, "async_get_platforms",
                    lambda _h, _d, _p=picker: [SimpleNamespace(entities={"z": _p})],
                )
                button = btn.SmartZoneButton(roomba, BLID, entry)
                button.hass = hass
                try:
                    await button.async_press()
                    out[f"C3.zone_button/{picked}/{suffix}"] = _classic_sent(roomba)
                except Exception as err:  # noqa: BLE001 - a refusal is a result too
                    out[f"C3.zone_button/{picked}/{suffix}"] = f"refused: {type(err).__name__}"
            # C4: the favourite, through the button and through run_favorite.
            entry, roomba = classic_entry(hass, versions=versions)
            button = btn.FavoriteButton(roomba, BLID, entry, favorite)
            button.hass = hass
            await button.async_press()
            out[f"C4.favorite_button/{suffix}"] = _classic_sent(roomba)
            entry, roomba = classic_entry(hass, versions=versions)
            entry.runtime_data.cloud_coordinator.data["favorites"] = [favorite]
            await favorites.async_run_classic_favorite(hass, entry, "FAV1")
            out[f"C4.run_favorite/{suffix}"] = _classic_sent(roomba)
            # C5: repeat the last mission.
            entry, roomba = classic_entry(
                hass, versions=versions, state_extra={"lastCommand": {"command": "start", **saved}},
            )
            button = btn.RepeatLastMissionButton(roomba, BLID, entry)
            button.hass = hass
            await button.async_press()
            out[f"C5.repeat_last/{suffix}"] = _classic_sent(roomba)
    select.show(None)
    return out


async def _classic_vacuum_cases(hass: Any, select: _Select) -> dict[str, Any]:
    from custom_components.roomba_plus.vacuum import IRobotVacuum

    out: dict[str, Any] = {}
    regions = [{"region_id": "1", "type": "rid"}, {"region_id": "7", "type": "zid"}]
    for versions in VERSIONS:
        for sel, option in SELECTS.items():
            select.show(option)
            suffix = f"{versions}/select_{sel}"
            for name, params in {
                "regions_with_map": {"pmap_id": MAP_A, "regions": regions},
                "regions_with_saved_version": {"pmap_id": MAP_A, "user_pmapv_id": SAVED_VERSION, "regions": regions},
                "regions_without_map": {"regions": regions},
            }.items():
                entry, roomba = classic_entry(hass, versions=versions)
                vacuum = IRobotVacuum(roomba, BLID, entry)
                vacuum.hass = hass
                try:
                    await vacuum.async_send_command("start", dict(params))
                    out[f"C6.send_command/{name}/{suffix}"] = _classic_sent(roomba)
                except Exception as err:  # noqa: BLE001 - a refusal is a result too
                    out[f"C6.send_command/{name}/{suffix}"] = f"refused: {type(err).__name__}"
            entry, roomba = classic_entry(hass, versions=versions)
            vacuum = IRobotVacuum(roomba, BLID, entry)
            vacuum.hass = hass
            await vacuum._async_send_start(vacuum._start_mode())
            out[f"C7.whole_house_start/{suffix}"] = _classic_sent(roomba)
    select.show(None)
    return out


# ── Prime ────────────────────────────────────────────────────────────────


def prime_entry(hass: Any) -> tuple[Any, Any]:
    """A Prime entry whose robot records what it is sent."""
    robot = prime_client()
    robot.blid = BLID
    robot.send_routine_command_via_cmd_topic = AsyncMock(return_value=True)
    robot.send_simple_command = AsyncMock(return_value=True)
    data = make_runtime_data()
    data.blid = BLID
    data.roomba = None
    data.prime_robot = robot
    data.prime_rest = robot
    data.hass_ref = hass
    data.connection_type = ConnectionType.CLOUD_ONLY
    data.prime_status_coordinator = SimpleNamespace(data={})
    entry = SimpleNamespace(
        entry_id="ENTRY-PRIME", title="Robot", options={}, data={"blid": BLID},
        runtime_data=data, unique_id=BLID,
    )
    return entry, robot


def _prime_sent(robot: Any) -> list[Any]:
    routines = [_plain(c.args[0]) for c in robot.send_routine_command_via_cmd_topic.await_args_list]
    simple = [_plain(["simple", *c.args]) for c in robot.send_simple_command.await_args_list]
    return routines + simple


async def _prime_cases(hass: Any, select: _Select) -> dict[str, Any]:
    from custom_components.roomba_plus.room_cleaning import PrimeRoomCleaning

    out: dict[str, Any] = {}
    calls: dict[str, tuple[list[str], dict[str, Any]]] = {
        "rooms": (["1", "2"], {}),
        "rooms_unordered": (["1", "2"], {"ordered": False}),
        "zone": (["zid_7"], {}),
        "room_and_zone": (["1", "zid_7"], {}),
        "mode_per_room": (["1", "2"], {"operating_mode": [4, None]}),
        "mode_for_all": (["1", "2"], {"operating_mode": [4]}),
        "two_pass_and_suction": (["1", "2"], {"two_pass": [True, None], "suction_level": [None, 3]}),
        "scrub": (["1"], {"smart_scrub": [True]}),
    }
    for sel, option in SELECTS.items():
        select.show(option)
        for name, (ids, kwargs) in calls.items():
            entry, robot = prime_entry(hass)
            backend = PrimeRoomCleaning(entry.runtime_data, entry, hass)
            await backend._send_region_command(
                MAP_A, list(ids),
                ordered=kwargs.get("ordered", True),
                two_pass=kwargs.get("two_pass"),
                suction_level=kwargs.get("suction_level"),
                operating_mode=kwargs.get("operating_mode"),
                smart_scrub=kwargs.get("smart_scrub"),
            )
            out[f"P1.region_command/{name}/select_{sel}"] = _prime_sent(robot)
    # P2: a favourite, run through the service's helper.
    from roombapy_prime.models.favorites import FavoriteV1

    from custom_components.roomba_plus.favorites import async_run_favorite

    from roombapy_prime.models.mission_control import (
        CommandParams, MissionCommandType, Region, RegionType, RoutineCommand,
    )

    favorite = FavoriteV1(
        favorite_id="FAV1", name="Kitchen",
        command_defs=[RoutineCommand(
            command_type=MissionCommandType.START, asset_id=BLID, map_id=MAP_A, ordered=1,
            regions=[Region(region_id="1", region_type=RegionType.RID,
                            params=CommandParams(operating_mode=2))],
        )],
    )
    for sel, option in SELECTS.items():
        select.show(option)
        entry, robot = prime_entry(hass)
        robot.get_favorites = AsyncMock(return_value=[favorite])
        await async_run_favorite(entry, "FAV1")
        out[f"P2.run_favorite/select_{sel}"] = _prime_sent(robot)
    select.show(None)
    return out


async def record_all(hass: Any, monkeypatch: Any) -> dict[str, Any]:
    """What every path sends, for every scenario."""
    from custom_components.roomba_plus import services

    async def _send_only(_hass: Any, _entry: Any, _what: str, send: Callable[[], Awaitable[Any]]) -> Any:
        return await send()

    monkeypatch.setattr(services, "async_send_watched", _send_only)
    monkeypatch.setattr(services, "watch_for_swallowed_command", lambda *a, **k: None)
    select = _Select(hass)
    out: dict[str, Any] = {}
    out.update(await _classic_backend_cases(hass, select))
    out.update(await _classic_button_cases(hass, select, monkeypatch))
    out.update(await _classic_vacuum_cases(hass, select))
    out.update(await _prime_cases(hass, select))
    return dict(sorted(out.items()))
