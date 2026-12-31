"""The values the entities show, for a recording played through the real setup.

A recording or a cloud history goes in where it does in a home (the
robot's messages, the cloud's answers); what comes out is read from
Home Assistant's state machine. Nothing in between is built by hand.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity

from tests.replay import PrimeReplay, Replay

RECORDINGS = Path(__file__).parent / "fixtures" / "recordings"
PLATFORMS = (
    "binary_sensor", "button", "calendar", "device_tracker", "event", "image", "select", "sensor",
    "switch", "todo", "vacuum",
)

#: The SKU a Prime recording is played with: it names only the first letter.
PRIME_SKUS = {"g": "G282240", "f": "F155020", "x": "X185020", "n": "N185020"}

#: Home Assistant adds these, or they are new in every run: they say nothing
#: about a mission. `guide` is a signed address, and `guide_id` names the guide.
_NOT_A_VALUE = frozenset({
    "access_token", "attribution", "device_class", "entity_picture", "entry_id",
    "friendly_name", "guide", "icon", "options", "state_class", "unit_of_measurement",
    # Home Assistant's own for a tracker, not in every version.
    "in_zones", "tracking_type",
})
#: The recording itself, once more.
_LEFT_OUT = frozenset({"sensor.raw_state"})

Values = dict[str, dict[str, Any]]


def load_recording(name: str) -> dict[str, Any]:
    recording: dict[str, Any] = json.loads((RECORDINGS / name).read_text(encoding="utf-8"))
    return recording


def enable_every_entity(monkeypatch: Any) -> None:
    """Entities off by default are set up too."""
    monkeypatch.setattr(Entity, "entity_registry_enabled_default", True)


def entity_values(hass: Any, entry: Any) -> Values:
    """State and attributes by `platform.key`, the key being the unique
    id without the robot's: it outlives a new name or entity id."""
    values: Values = {}
    prefix = str(entry.unique_id)
    for registered in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id):
        state = hass.states.get(registered.entity_id)
        if state is None:
            continue
        key = f"{registered.domain}.{registered.unique_id.split(prefix)[-1].strip('_')}"
        if key in _LEFT_OUT:
            continue
        assert key not in values, key
        values[key] = {"state": state.state, **{
            name: value for name, value in state.attributes.items() if name not in _NOT_A_VALUE
        }}
    # As JSON has it: a tuple is a list, a date its text.
    return dict(sorted(json.loads(json.dumps(values, default=str)).items()))


async def play_to_the_end(
    hass: Any, monkeypatch: Any, freezer: Any, name: str,
) -> tuple[Values, Values]:
    """The values halfway through a recording and after it.

    A Classic robot's last mission message is sent three more times, 30 s
    apart, as in tests/test_recorded_missions.py: some recordings stop
    before the robot has said a second time that it is done."""
    recording = load_recording(name)
    enable_every_entity(monkeypatch)
    # Home Assistant's clock starts with the recording's.
    freezer.move_to(datetime.fromisoformat(recording["started_at"]).astimezone(UTC))
    messages = recording["messages"]
    halfway = len(messages) // 2
    end = float(messages[-1]["t"])
    if recording["robot"]["generation"] == "prime":
        prime = PrimeReplay(hass, monkeypatch)
        sku = PRIME_SKUS[str(recording["robot"]["sku_prefix"]).lower()]
        entry = await prime.setup_from(recording, sku=sku, platforms=PLATFORMS)
        await prime.play({**recording, "messages": messages[:halfway]}, freezer=freezer)
        during = entity_values(hass, entry)
        await prime.play(recording, freezer=freezer, start=halfway)
        await prime.run_timers_until(end + 90, freezer)
        after = entity_values(hass, entry)
        await prime.unload()
        return during, after
    robot = Replay(hass, monkeypatch)
    entry = await robot.setup_from(recording, platforms=PLATFORMS)
    await robot.play({**recording, "messages": messages[:halfway]}, freezer=freezer)
    during = entity_values(hass, entry)
    await robot.play({**recording, "messages": messages[halfway:]}, freezer=freezer)
    last = [m["reported"]["cleanMissionStatus"] for m in messages
            if "cleanMissionStatus" in m["reported"]][-1]
    for repeat in (1, 2, 3):
        await robot.run_timers_until(end + 30 * repeat, freezer)
        await robot.at(end + 30 * repeat, {"cleanMissionStatus": last})
    after = entity_values(hass, entry)
    await robot.unload()
    return during, after


async def play_on_an_account(
    hass: Any, monkeypatch: Any, freezer: Any, name: str, cloud: Any, filed: Any,
) -> Values:
    """The values once a Classic recording of one mission has played on a
    robot with an iRobot account (tests/fake_irobot_cloud.py). The cloud
    files the mission as it ends: `filed(start, end, number)` gives its
    record."""
    recording = load_recording(name)
    enable_every_entity(monkeypatch)
    freezer.move_to(datetime.fromisoformat(recording["started_at"]).astimezone(UTC))
    robot = Replay(hass, monkeypatch)
    robot.clock.epoch = datetime.fromisoformat(recording["started_at"]).timestamp()
    statuses = [m["reported"]["cleanMissionStatus"] for m in recording["messages"]
                if "cleanMissionStatus" in m["reported"]]
    start = max(status["mssnStrtTm"] for status in statuses)

    def _file(_event: Any) -> None:
        cloud.report_mission(
            robot.blid, filed(start, int(robot.clock.time()), statuses[-1]["nMssn"]))

    hass.bus.async_listen("roomba_plus_mission_completed", _file)
    entry = await robot.setup(recording["initial"], cloud=cloud, platforms=PLATFORMS)
    await robot.play(recording, freezer=freezer)
    values = entity_values(hass, entry)
    await robot.unload()
    return values


async def values_on_an_account(
    hass: Any, monkeypatch: Any, freezer: Any, cloud: Any, reported: dict[str, Any], now: int,
) -> Values:
    """The values of a Classic robot idle on its dock at `now`, with what
    its iRobot account holds."""
    enable_every_entity(monkeypatch)
    freezer.move_to(datetime.fromtimestamp(now, UTC))
    robot = Replay(hass, monkeypatch)
    robot.clock.epoch = float(now)
    entry = await robot.setup(reported, cloud=cloud, platforms=PLATFORMS)
    await robot.run_timers_until(120, freezer)
    values = entity_values(hass, entry)
    await robot.unload()
    return values
