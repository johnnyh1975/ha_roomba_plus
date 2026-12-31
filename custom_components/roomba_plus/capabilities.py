"""What a robot can do, decided here only.

Imports `const`, `models` and the library, and none of them imports this module.
Why: docs/development/capabilities.md#one-answer-for-the-entity-and-the-diagnostics
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store

from .const import (
    CLEAN_BASE_SEEN_KEY,
    CONF_MAP_ENABLED,
    DEFAULT_MAP_ENABLED,
    DOCKED_PHASES,
    DOMAIN,
    RobotProfile,
    clean_base_answers,
    get_robot_profile,
    has_clean_base,
)
from .models import ConnectionType, MapCapability, RoombaConfigEntry
from .reported_state import loaded_data, roomba_reported_state

if TYPE_CHECKING:
    from .models import RoombaData

_LOGGER = logging.getLogger(__name__)

Generation = Literal["classic", "prime"]
Kind = Literal["vacuum", "mop", "combo"]
Position = Literal["pose", "claimed", "none"]
Dock = Literal["clean_base", "plain", "unknown"]

#: What `compute` reads. A message without any of these changes nothing.
SIGNAL_KEYS: frozenset[str] = frozenset(
    {"cap", "sku", "pmaps", "pose", "detectedPad", "dock", "carpetBoost", "vacHigh"}
)


@dataclass(frozen=True)
class Offer:
    """Whether something is offered, else the first reason against it."""

    offered: bool
    reason: str | None = None


@dataclass(frozen=True)
class RobotCapabilities:
    """What one robot can do. Made by `compute` only."""

    generation: Generation
    transport: ConnectionType
    #: SMART on Prime too. `RoombaData.map_capability` is another thing: see `local_map_tier`.
    map_tier: MapCapability
    #: "pose": it sends positions. "claimed": it says so and sent none. "none".
    position: Position
    #: It says that it sends positions, true or not. A 600 does not.
    pose_claimed: bool
    #: "mop": a Braava. "combo": pad and brushes. "vacuum": no pad.
    kind: Kind
    has_pad: bool
    dock: Dock
    carpet_boost: bool
    #: Always on Prime.
    cloud: bool
    parts_counter: Literal["cloud", "integration"]
    sku_prefix: str | None
    profile: RobotProfile | None


    @property
    def is_prime(self) -> bool:
        return self.generation == "prime"

    @property
    def is_braava(self) -> bool:
        """A mop without brushes."""
        return self.kind == "mop"

    @property
    def has_brushes(self) -> bool:
        """Brushes, bin and filter. Not on a Braava."""
        return self.kind != "mop"

    @property
    def has_clean_base(self) -> bool:
        return self.dock == "clean_base"

    @property
    def has_smart_map(self) -> bool:
        """Maps that last."""
        return self.map_tier is MapCapability.SMART

    def setup_view(self) -> dict[str, str]:
        """What setup goes by."""
        return {
            "generation": self.generation,
            "map_tier": self.map_tier.value,
            "kind": self.kind,
            "dock": self.dock,
        }


def _kind(reported: Mapping[str, Any], sku: str | None) -> Kind:
    has_pad = "detectedPad" in reported
    braava = sku[0].lower() == "m" if sku else has_pad
    if braava:
        return "mop"
    return "combo" if has_pad else "vacuum"


def _map_tier(transport: ConnectionType, reported: Mapping[str, Any]) -> MapCapability:
    if transport is ConnectionType.CLOUD_ONLY:
        return MapCapability.SMART
    if reported.get("pmaps"):
        return MapCapability.SMART
    cap = reported.get("cap")
    if isinstance(cap, dict) and (cap.get("pose") or 0) >= 1:
        return MapCapability.EPHEMERAL
    return MapCapability.NONE


def _pose_claimed(reported: Mapping[str, Any]) -> bool:
    cap = reported.get("cap")
    return isinstance(cap, dict) and (cap.get("pose") or 0) >= 1


def _position(reported: Mapping[str, Any]) -> Position:
    if reported.get("pose") is not None:
        return "pose"
    return "claimed" if _pose_claimed(reported) else "none"


def _dock(reported: Mapping[str, Any]) -> Dock:
    if has_clean_base(dict(reported)):
        return "clean_base"
    return "plain" if isinstance(reported.get("dock"), dict) else "unknown"


def _carpet_boost(reported: Mapping[str, Any]) -> bool:
    # Robots without the hardware send the keys too, so the block counts where there is one.
    cap = reported.get("cap")
    if isinstance(cap, dict) and cap:
        return cap.get("carpetBoost") == 1
    return "carpetBoost" in reported and "vacHigh" in reported


def compute(
    transport: ConnectionType,
    reported: Mapping[str, Any] | None,
    *,
    cloud: bool,
    sku: str | None = None,
) -> RobotCapabilities:
    """What the robot can do, from what it reports. `sku` is for Prime, whose state has none."""
    state: Mapping[str, Any] = reported if isinstance(reported, Mapping) else {}
    raw_sku = sku if sku else state.get("sku")
    robot_sku = raw_sku if isinstance(raw_sku, str) and raw_sku else None
    prime = transport is ConnectionType.CLOUD_ONLY
    battery = state.get("batteryType")
    return RobotCapabilities(
        generation="prime" if prime else "classic",
        transport=transport,
        map_tier=_map_tier(transport, state),
        position=_position(state),
        pose_claimed=_pose_claimed(state),
        kind=_kind(state, robot_sku),
        has_pad="detectedPad" in state,
        dock=_dock(state),
        carpet_boost=False if prime else _carpet_boost(state),
        cloud=prime or cloud,
        parts_counter="cloud" if (prime or cloud) else "integration",
        sku_prefix=robot_sku[:1].lower() if robot_sku else None,
        profile=get_robot_profile(robot_sku, battery if isinstance(battery, str) else None),
    )


_PRIME_THING_SHADOW = "classic"


def smart_scrub(entry: RoombaConfigEntry) -> bool | None:
    """Whether it can scrub, from `cap.scrub`. None while it has not said."""
    data = loaded_data(entry)
    if data is not None and data.connection_type is ConnectionType.CLOUD_ONLY:
        shadows = (data.prime_status_coordinator.data if data.prime_status_coordinator is not None else None) or {}
        cap = (shadows.get(_PRIME_THING_SHADOW) or {}).get("cap")
    else:
        cap = roomba_reported_state(data.roomba if data is not None else None).get("cap")
    level = cap.get("scrub") if isinstance(cap, dict) else None
    return None if not isinstance(level, int) else level >= 1


def _prime_pp_wet_lvl(entry: RoombaConfigEntry) -> int | None:
    data = loaded_data(entry)
    if data is None:
        return None
    if data.connection_type is not ConnectionType.CLOUD_ONLY:
        return None
    shadows = (data.prime_status_coordinator.data if data.prime_status_coordinator is not None else None) or {}
    cap = (shadows.get(_PRIME_THING_SHADOW) or {}).get("cap")
    level = cap.get("ppWetLvl") if isinstance(cap, dict) else None
    return level if isinstance(level, int) and not isinstance(level, bool) else None


def pad_wetness_levels(entry: Any) -> int | None:
    """How many levels of wetness a Prime start can choose from, None where not known."""
    level = _prime_pp_wet_lvl(entry)
    if level is None:
        return None
    return 0 if level <= 1 else min(level, 3)


def pad_wetness_key(entry: Any) -> str:
    """The key for the wetness: `padPlate` with three levels, else `reusable`, as in the app."""
    return "padPlate" if _prime_pp_wet_lvl(entry) == 3 else "reusable"


def local_map_tier(caps: RobotCapabilities, *, map_enabled: bool) -> MapCapability:
    """What the Classic maps work with. NONE on Prime, and with the map switched off."""
    if caps.is_prime or not map_enabled:
        return MapCapability.NONE
    return caps.map_tier


def keeps_no_persistent_map(reported: Mapping[str, Any] | None) -> bool:
    """Whether it says that it keeps no map. A new i-series only has none yet."""
    cap = reported.get("cap") if isinstance(reported, Mapping) else None
    if not isinstance(cap, dict) or not cap:
        return False
    return not keeps_persistent_maps(cap)


def cap_number(cap: Any, key: str) -> int:
    """A number of the block, 0 for anything else: some firmware sends null."""
    value = cap.get(key) if isinstance(cap, Mapping) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def keeps_persistent_maps(cap: Any) -> bool:
    """Whether it says that it keeps maps."""
    return cap_number(cap, "pmaps") > 0 or cap_number(cap, "maps") > 1


def clean_area_offer(
    caps: RobotCapabilities,
    reported: Mapping[str, Any] | None,
    *,
    room_list: bool,
    home_assistant_has_it: bool,
) -> Offer:
    """Whether `vacuum.clean_area` is offered, else the first reason.

    `room_list`: there are rooms it can be sent to, and then it is offered.
    Why: docs/development/capabilities.md#one-answer-for-the-entity-and-the-diagnostics
    """
    if not home_assistant_has_it:
        return Offer(False, "home_assistant_too_old")
    if caps.kind == "mop":
        return Offer(False, "braava")
    if room_list:
        return Offer(True)
    if keeps_no_persistent_map(reported):
        return Offer(False, "no_persistent_map")
    return Offer(False, "no_room_data")


def changed_since_setup(
    at_setup: RobotCapabilities | None, now: RobotCapabilities | None
) -> dict[str, dict[str, str]]:
    """What is different from what setup went by."""
    if at_setup is None or now is None:
        return {}
    before, after = at_setup.setup_view(), now.setup_view()
    return {
        key: {"at_setup": before[key], "now": after[key]}
        for key in before if before[key] != after[key]
    }


def refresh(
    caps: RobotCapabilities | None,
    delta: Mapping[str, Any] | None,
    reported: Mapping[str, Any] | None,
    *,
    cloud: bool,
    sku: str | None = None,
) -> RobotCapabilities | None:
    """The answer after a message. The same object where nothing changed."""
    if caps is None or not isinstance(delta, Mapping) or not (SIGNAL_KEYS & delta.keys()):
        return caps
    fresh = compute(caps.transport, reported, cloud=cloud, sku=sku)
    return caps if fresh == caps else fresh


def of_state(reported: Mapping[str, Any] | None) -> RobotCapabilities:
    """The answer for a Classic robot from its state alone."""
    return compute(ConnectionType.LOCAL_PUSH, reported, cloud=False)


def of(entry: RoombaConfigEntry, reported: Mapping[str, Any] | None = None) -> RobotCapabilities:
    """The answer for an entry."""
    data = loaded_data(entry)
    caps = data.capabilities if data is not None else None
    if isinstance(caps, RobotCapabilities):
        return caps
    transport = data.connection_type if data is not None else None
    if not isinstance(transport, ConnectionType):
        transport = ConnectionType.LOCAL_PUSH
    sku = getattr(data.prime_serial_info if data is not None else None, "sku", None)
    cloud = bool(getattr(entry, "data", None) and entry.data.get("irobot_username"))
    return compute(transport, reported, cloud=cloud, sku=sku if isinstance(sku, str) else None)


def make_classic_listener(
    entry: RoombaConfigEntry, hass: HomeAssistant | None = None
) -> Callable[[Any], None]:
    """Keeps the answer current, and reloads once when a map or a Clean Base came late.

    Registered before the platforms, so that they read the new answer.
    Why: docs/development/capabilities.md#what-setup-decided-stays-until-a-reload
    """
    cloud = bool(getattr(entry, "data", {}).get("irobot_username"))
    reload_waiting: str | None = None
    cancel_reload: Callable[[], None] | None = None

    def _cancel_reload() -> None:
        nonlocal cancel_reload
        if cancel_reload is not None:
            cancel_reload()
            cancel_reload = None

    @callback
    def _reload(_now: Any) -> None:
        # Once only: the old connection may still deliver.
        nonlocal cancel_reload, reload_waiting
        cancel_reload = None
        reason, reload_waiting = reload_waiting, None
        assert hass is not None  # the timer is started only with one
        if reason == _FIRST_MAP:
            hass.data.setdefault(_RELOADED_FOR_MAP, set()).add(entry.entry_id)
        _LOGGER.info(
            "%s: %s; reloading to add its entities",
            getattr(entry, "title", "Roomba+"), reason,
        )
        hass.config_entries.async_schedule_reload(entry.entry_id)

    def _reload_when_quiet(reported: Mapping[str, Any]) -> None:
        nonlocal cancel_reload
        if reload_waiting is None or hass is None:
            return
        if not _idle_on_the_dock(reported):
            _cancel_reload()
        elif cancel_reload is None:
            cancel_reload = async_call_later(hass, CLEAN_BASE_RELOAD_QUIET_SEC, _reload)

    def _remember(reported: dict[str, Any]) -> None:
        nonlocal reload_waiting
        reported[CLEAN_BASE_SEEN_KEY] = True
        if hass is None:
            return
        # An unload waits for this.
        entry.async_create_task(
            hass, _async_note(hass, entry.entry_id), "roomba_plus_clean_base_seen"
        )
        at_setup = entry.runtime_data.capabilities_at_setup
        if at_setup is not None and not at_setup.has_clean_base:
            reload_waiting = "the dock answered as a Clean Base"
            entry.async_on_unload(_cancel_reload)

    def _note_first_map() -> None:
        """The first map came after setup: reload once per start of Home Assistant.

        Why: docs/development/capabilities.md#what-setup-decided-stays-until-a-reload
        """
        nonlocal reload_waiting
        at_setup = entry.runtime_data.capabilities_at_setup
        now = entry.runtime_data.capabilities
        if (
            hass is None or reload_waiting is not None or at_setup is None or now is None
            or at_setup.has_smart_map or not now.has_smart_map
            or not entry.options.get(CONF_MAP_ENABLED, DEFAULT_MAP_ENABLED)
        ):
            return
        if entry.entry_id in hass.data.get(_RELOADED_FOR_MAP, ()):
            return
        reload_waiting = _FIRST_MAP
        entry.async_on_unload(_cancel_reload)

    def _on_message(decoded: Any) -> None:
        data = entry.runtime_data
        delta = (decoded.get("state") or {}).get("reported") if isinstance(decoded, dict) else None
        reported = roomba_reported_state(data.roomba)
        if (
            isinstance(delta, Mapping) and "dock" in delta
            and reported.get(CLEAN_BASE_SEEN_KEY) is not True
            and clean_base_answers(reported)
        ):
            _remember(reported)
        data.capabilities = refresh(data.capabilities, delta, reported, cloud=cloud)
        _note_first_map()
        _reload_when_quiet(reported)

    return _on_message


_RELOADED_FOR_MAP = f"{DOMAIN}_reloaded_for_map"
_FIRST_MAP = "the robot reported its first saved map"

#: Longer than the end of a mission and the first two questions to the cloud after it.
#: Why: docs/development/capabilities.md#what-setup-decided-stays-until-a-reload
CLEAN_BASE_RELOAD_QUIET_SEC = 900


def _idle_on_the_dock(reported: Mapping[str, Any]) -> bool:
    """Whether it stands on the dock without a mission."""
    status = reported.get("cleanMissionStatus")
    if not isinstance(status, Mapping):
        return False
    return status.get("cycle") in (None, "", "none") and status.get("phase") in DOCKED_PHASES


async def _async_note(hass: HomeAssistant, entry_id: str) -> None:
    try:
        await CapabilityStore(hass, entry_id).async_note_clean_base()
    except Exception:  # noqa: BLE001 - a memory is best effort
        _LOGGER.debug("Capabilities: could not keep the Clean Base", exc_info=True)


def note_prime(data: RoombaData) -> None:
    """Keep the answer of a Prime robot current."""
    status = data.prime_status_coordinator
    current = ((status.data if status is not None else None) or {}).get("ro-currentstate")
    sku = getattr(data.prime_serial_info if data is not None else None, "sku", None)
    fresh = compute(ConnectionType.CLOUD_ONLY, current, cloud=True, sku=sku)
    if fresh != data.capabilities:
        data.capabilities = fresh
    if data.capabilities_at_setup is None:
        data.capabilities_at_setup = data.capabilities


async def async_check_classification(hass: HomeAssistant, entry: RoombaConfigEntry) -> None:
    """Compare with the last setup. Never raises.

    Why: docs/development/capabilities.md#a-robot-sorted-differently-is-a-migration
    """
    caps = entry.runtime_data.capabilities
    if caps is None:
        return
    try:
        await CapabilityStore(hass, entry.entry_id).async_check(entry, caps)
    except Exception:  # noqa: BLE001 - a classification note must not fail a setup
        _LOGGER.debug("Capabilities: classification check failed", exc_info=True)


_STORE_VERSION = 1

async def _forget_estcap_on_the_900_scale(hass: HomeAssistant, entry: RoombaConfigEntry) -> None:
    """Forget what was learned of the battery on the scale of a 900."""
    data = loaded_data(entry)
    maintenance = data.maintenance_store if data is not None else None
    if maintenance is not None and maintenance.baseline_estcap is not None:
        maintenance.baseline_estcap = None
        await maintenance.async_save(hass, entry.entry_id)
        _LOGGER.info("%s: battery capacity baseline is learned again", entry.title)
    learned = data.robot_profile_store if data is not None else None
    if learned is not None and (
        learned.last_estcap_mah is not None or learned.estcap_noise_count
    ):
        learned.forget_battery_readings()
        await learned.async_save(hass, entry.entry_id)


#: (field, old, new): the step to run once.
MIGRATIONS: dict[tuple[str, str, str], Callable[[HomeAssistant, Any], Any]] = {
    ("profile", "900-series", "600-series"): _forget_estcap_on_the_900_scale,
    ("profile", "900-series", "none"): _forget_estcap_on_the_900_scale,
}


def _stored_view(caps: RobotCapabilities) -> dict[str, str]:
    """What is stored. Without a part number no profile: it is not known yet."""
    view = caps.setup_view()
    if caps.sku_prefix is not None:
        view["profile"] = caps.profile.name if caps.profile is not None else "none"
    return view


def _before_the_store(caps: RobotCapabilities) -> dict[str, str]:
    """What a version without this store had decided: every "R" had the profile of a 900."""
    return {"profile": "900-series"} if caps.sku_prefix == "r" else {}


def store_key(entry_id: str) -> str:
    return f"roomba_plus_capabilities_{entry_id}"


class CapabilityStore:
    """What the last setup decided."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._hass = hass
        self._store: Store[dict[str, str]] = Store(hass, _STORE_VERSION, store_key(entry_id))

    async def async_check(self, entry: Any, caps: RobotCapabilities) -> list[tuple[str, str, str]]:
        """[(field, old, new)] since the last setup, after the steps for them have run."""
        known = await self._store.async_load()
        view = _stored_view(caps)
        last = {**_before_the_store(caps), **(known if isinstance(known, dict) else {})}
        changes = [
            (key, str(last[key]), view[key])
            for key in view if key in last and str(last[key]) != view[key]
        ]
        for change in changes:
            migration = MIGRATIONS.get(change)
            if migration is None:
                _LOGGER.info(
                    "%s: classification changed since the last setup (%s: %s -> %s); "
                    "no migration needed",
                    getattr(entry, "title", "Roomba+"), *change,
                )
                continue
            _LOGGER.info(
                "%s: classification changed (%s: %s -> %s); migrating",
                getattr(entry, "title", "Roomba+"), *change,
            )
            await migration(self._hass, entry)
        keep = {**known, **view} if isinstance(known, dict) else view
        if known != keep:
            await self._store.async_save(keep)
        return changes

    async def async_clean_base_seen(self) -> bool:
        """Whether this dock has answered as a Clean Base before."""
        known = await self._store.async_load()
        return isinstance(known, dict) and known.get(_CLEAN_BASE_SEEN) == "1"

    async def async_note_clean_base(self) -> None:
        """Remember that it has."""
        known = await self._store.async_load()
        keep = dict(known) if isinstance(known, dict) else {}
        if keep.get(_CLEAN_BASE_SEEN) != "1":
            keep[_CLEAN_BASE_SEEN] = "1"
            await self._store.async_save(keep)


#: Not the older key, which was also set for plain docks.
_CLEAN_BASE_SEEN = "clean_base_answered"


async def async_recall_clean_base(
    hass: HomeAssistant, entry_id: str, reported: dict[str, Any]
) -> None:
    """At setup, first: a silent Clean Base is one. Never raises."""
    try:
        store = CapabilityStore(hass, entry_id)
        if clean_base_answers(reported):
            await store.async_note_clean_base()
            reported[CLEAN_BASE_SEEN_KEY] = True
        elif await store.async_clean_base_seen():
            reported[CLEAN_BASE_SEEN_KEY] = True
    except Exception:  # noqa: BLE001 - a memory must not fail a setup
        _LOGGER.debug("Capabilities: Clean Base memory unavailable", exc_info=True)


def as_diagnostics(
    at_setup: RobotCapabilities | None, now: RobotCapabilities | None
) -> dict[str, Any]:
    """For the diagnostics, without part number."""
    def _plain(caps: RobotCapabilities | None) -> dict[str, Any] | None:
        if caps is None:
            return None
        found = asdict(replace(caps, profile=None))
        found.pop("profile", None)
        found["transport"] = caps.transport.value
        found["map_tier"] = caps.map_tier.value
        found["profile"] = caps.profile.name if caps.profile is not None else None
        return found

    return {
        "now": _plain(now),
        "changed_since_setup": changed_since_setup(at_setup, now),
    }
