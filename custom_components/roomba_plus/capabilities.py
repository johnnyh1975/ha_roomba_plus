"""What a robot can do, decided in one place (4.7-4).

WHY. The largest class of field fixes since 4.5.1 was one decision made
at several places, each from a different signal: a Clean Base detected
at a plain charging dock (4.6.0), the Combo pad shown only on a Braava
(4.6.12), `is_mop` asked where `is_braava` was meant -- "the fourteenth
site of the same mistake" -- and the conditions for `vacuum.clean_area`
written three times, in two orders, in two modules. When the copies
disagree, the robot is offered one thing and the diagnostics explain
another.

WHAT. `compute()` reads the raw signals -- the transport, the reported
state's `cap`, `sku`, `pmaps`, `pose`, `detectedPad`, `dock`, the
cloud account -- and nothing else does that for a new decision. The
answer is a frozen `RobotCapabilities`. Questions that combine signals
(`clean_area_offer`) are answered here too, with their reason, so the
entity that offers a feature and the diagnostics that explain its
absence read the same value.

WHEN (decided 28.11., E1). At setup, and again whenever a message
changes one of the signals (`refresh`). What setup decided from it --
which platforms, which entities -- stays until the entry is reloaded;
checks made while running (`supported_features`) read the current
value. Where the two differ in something setup decided, the
diagnostics say so (`changed_since_setup`).

ACROSS VERSIONS (E2). A robot whose classification changes between two
versions of this code -- as the Essential's did -- is a migration, not
a surprise: `CapabilityStore` keeps the last classification per entry,
and a difference at setup runs the named migration for it, or is logged
when there is none.

It imports only `const`, `models` and the library's SKU table, and
neither of those imports it: reading capabilities cannot close a cycle.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any, Literal

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from roombapy_prime.auth import is_classic_sku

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

#: The reported keys `compute` reads. A message that carries none of them
#: cannot change the answer, so `refresh` does not recompute for it.
SIGNAL_KEYS: frozenset[str] = frozenset(
    {"cap", "sku", "pmaps", "pose", "detectedPad", "dock", "carpetBoost", "vacHigh"}
)


@dataclass(frozen=True)
class Offer:
    """Whether a capability is offered, and if not, the first reason."""

    offered: bool
    reason: str | None = None


@dataclass(frozen=True)
class RobotCapabilities:
    """One robot's capabilities. Build it with `compute`, nowhere else."""

    generation: Generation
    transport: ConnectionType
    #: What the robot's maps are: SMART keeps them between missions,
    #: EPHEMERAL draws one per mission from its position, NONE has none.
    #: A Prime robot is SMART. Not the same as `RoombaData.map_capability`,
    #: which is the Classic map pipeline's tier and NONE when the map
    #: option is off: see `local_map_tier`.
    map_tier: MapCapability
    #: "pose": positions are reported; "claimed": `cap.pose` says so but
    #: none has arrived (lewis i7, soho S9+); "none": no claim either.
    position: Position
    #: `cap.pose` says the robot reports positions -- a claim, true on a
    #: robot that sends none (see `position`). What a 600 lacks.
    pose_claimed: bool
    #: "mop" is a Braava (no vacuum hardware); "combo" has a pad AND
    #: brushes; "vacuum" has no pad.
    kind: Kind
    #: The robot reports a pad (`detectedPad`): pad entities have a value.
    has_pad: bool
    dock: Dock
    carpet_boost: bool
    #: An iRobot account is connected: always on Prime.
    cloud: bool
    #: Who counts the maintenance parts: the iRobot cloud (Prime, or a
    #: Classic robot with an account) or this integration from runtime.
    parts_counter: Literal["cloud", "integration"]
    sku_prefix: str | None
    #: Reference data (battery, part intervals) for the robot family.
    profile: RobotProfile | None

    # ── answers that combine signals ────────────────────────────────────────

    @property
    def is_prime(self) -> bool:
        return self.generation == "prime"

    @property
    def is_braava(self) -> bool:
        """A mop with no vacuum hardware at all."""
        return self.kind == "mop"

    @property
    def has_brushes(self) -> bool:
        """Vacuum hardware: brushes, bin, filter. A Braava has none."""
        return self.kind != "mop"

    @property
    def has_clean_base(self) -> bool:
        return self.dock == "clean_base"

    @property
    def has_smart_map(self) -> bool:
        """Persistent maps: a Classic robot reporting `pmaps`, or Prime."""
        return self.map_tier is MapCapability.SMART

    @property
    def offers_fan_speed(self) -> bool:
        """The vacuum card's speed control: Prime suction, Classic carpet boost."""
        return self.is_prime or self.carpet_boost

    def setup_view(self) -> dict[str, str]:
        """What setup decides from: generation, map tier, kind, dock."""
        return {
            "generation": self.generation,
            "map_tier": self.map_tier.value,
            "kind": self.kind,
            "dock": self.dock,
        }


def generation_for_sku(sku: str | None) -> Generation:
    """Classic only for an SKU known to be Classic; anything else is Prime.

    DECIDED 28.11. (4.7-6, "im Zweifel Prime"). Classic is the closed,
    older generation and its table is complete; every new model is
    Prime. An SKU in neither table is far more likely a new Prime robot
    than a missed Classic one, and a Classic robot that reports no SKU
    can still be added by hand.
    """
    return "classic" if is_classic_sku(sku) else "prime"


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
    # The capability block decides when there is one (4.2.15): robots
    # without the hardware report the keys too and ignore a write.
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
    """The capabilities from the raw signals.

    `reported` is the robot's reported state (Classic) or its
    `ro-currentstate` shadow (Prime). `sku` overrides the state's own,
    for Prime, whose SKU comes from the serial endpoint.
    """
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


#: Where a Prime robot keeps its `cap` block: the thing shadow, under
#: PrimeStatusCoordinator.CLASSIC_SHADOW_KEY.
_PRIME_THING_SHADOW = "classic"


def smart_scrub(entry: RoombaConfigEntry) -> bool | None:
    """Whether the robot can scrub (4.9.0, Card I23), from `cap.scrub`.

    0 is no, 1 and up yes (ScrubSupport: software only, whole job, per
    room); None while the robot has not said, as on every Classic robot
    seen so far. The card offers Smart Scrub on `False` no more.
    """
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
    """How many pad wetness levels a Prime run can take (Card I32).

    `cap.ppWetLvl` is a count (APK_WISCHNAESSE_RECHERCHE F3): up to 1
    no choice, 2 two levels, 3 and up three. None on Classic and while
    a Prime robot has not said.
    """
    level = _prime_pp_wet_lvl(entry)
    if level is None:
        return None
    return 0 if level <= 1 else min(level, 3)


def pad_wetness_key(entry: Any) -> str:
    """The one `padWetness` key a Prime start carries (Card I32):
    `padPlate` where `cap.ppWetLvl` is 3, else `reusable`, as the app's
    `resolvePadWetnessKey` decides (APK_WISCHNAESSE_RECHERCHE F1). Never
    `disposable`, and not by `detectedPad`."""
    return "padPlate" if _prime_pp_wet_lvl(entry) == 3 else "reusable"


def local_map_tier(caps: RobotCapabilities, *, map_enabled: bool) -> MapCapability:
    """The tier the Classic map pipeline runs at: `RoombaData.map_capability`.

    NONE on Prime (its maps come from the cloud, not this pipeline) and
    whenever the map option is off.
    """
    if caps.is_prime or not map_enabled:
        return MapCapability.NONE
    return caps.map_tier


def keeps_no_persistent_map(reported: Mapping[str, Any] | None) -> bool:
    """A robot that says it cannot keep a map between missions (900/600).

    By what its capability block says, not by the map tier: the tier is
    EPHEMERAL on an i-series whose maps have not arrived yet. Without a
    capability block nothing is concluded.
    """
    cap = reported.get("cap") if isinstance(reported, Mapping) else None
    if not isinstance(cap, dict) or not cap:
        return False
    return not keeps_persistent_maps(cap)


def cap_number(cap: Any, key: str) -> int:
    """A number from the capability block; 0 for anything else.

    Firmware does not always send numbers: an i1 on 2.6.0 sends `null`
    for a map capability (@hdrelon), and a comparison with it ended the
    setup.
    """
    value = cap.get(key) if isinstance(cap, Mapping) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def keeps_persistent_maps(cap: Any) -> bool:
    """The capability block says the robot keeps maps (Smart Map)."""
    return cap_number(cap, "pmaps") > 0 or cap_number(cap, "maps") > 1


def clean_area_offer(
    caps: RobotCapabilities,
    reported: Mapping[str, Any] | None,
    *,
    room_list: bool,
    home_assistant_has_it: bool,
) -> Offer:
    """`vacuum.clean_area`: offered, or the FIRST reason it is not.

    The one copy of the conditions. `supported_features` offers the
    feature exactly when this does, `withheld_features` reports this
    reason, and the vacuum's one-time log line says the same: before
    4.7 those were three copies in two orders.

    `room_list` is whether a room cleaning backend exists (rooms the
    robot can be sent to). A robot that has one is offered the feature,
    whatever else its capability block says.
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
    """What setup decided from that has changed since: reload to apply."""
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
    """The capabilities after one message: recomputed only if it carries a
    signal, the same object otherwise."""
    if caps is None or not isinstance(delta, Mapping) or not (SIGNAL_KEYS & delta.keys()):
        return caps
    fresh = compute(caps.transport, reported, cloud=cloud, sku=sku)
    return caps if fresh == caps else fresh


def of_state(reported: Mapping[str, Any] | None) -> RobotCapabilities:
    """A Classic robot's capabilities from its reported state alone.

    For a platform setup filter that is handed the state: what the robot
    can do, decided here rather than by a predicate of its own.
    """
    return compute(ConnectionType.LOCAL_PUSH, reported, cloud=False)


def of(entry: RoombaConfigEntry, reported: Mapping[str, Any] | None = None) -> RobotCapabilities:
    """The capabilities of an entry: the ones setup keeps current, or --
    for an entry set up without them -- computed from what is there."""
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
    """A roombapy message callback that keeps `capabilities` current.

    Registered before the platforms, so an entity reading the
    capabilities on the same message reads the new ones.

    A DOCK THAT ANSWERS AS A CLEAN BASE IS REMEMBERED (const.has_clean_base),
    and when setup decided without one -- started while it was silent,
    or new -- the entry is reloaded once, since the platforms decide at
    setup which entities exist.

    THE RELOAD WAITS UNTIL THE ROBOT HAS BEEN ON THE DOCK WITHOUT A
    MISSION FOR CLEAN_BASE_RELOAD_QUIET_SEC. A Clean Base that was silent at setup
    answers when the robot docks to empty its bin, before the mission is
    reported finished (@chebedewel's J7+, #286). A reload then set the
    entry up again on the running mission, which reported it as started a
    second time; a reload at the first message without a cycle cut off
    the mission's end, which takes a second end signal, and the cloud
    catch-up after it (review of 4.8.7). A timer starts the reload, so
    the rest of the message is handled by the entry it belongs to.
    """
    cloud = bool(getattr(entry, "data", {}).get("irobot_username"))
    #: What the reload is for, for the log line; None when none waits.
    reload_waiting: str | None = None
    cancel_reload: Callable[[], None] | None = None

    def _cancel_reload() -> None:
        nonlocal cancel_reload
        if cancel_reload is not None:
            cancel_reload()
            cancel_reload = None

    @callback
    def _reload(_now: Any) -> None:
        # Once: an old connection still delivering until it is closed
        # would otherwise start a timer that reloads the new entry.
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
        # Once per robot connection: the mark stays in its state.
        reported[CLEAN_BASE_SEEN_KEY] = True
        if hass is None:
            return
        # Awaited by an unload, so the reload below does not cut it off.
        entry.async_create_task(
            hass, _async_note(hass, entry.entry_id), "roomba_plus_clean_base_seen"
        )
        at_setup = entry.runtime_data.capabilities_at_setup
        if at_setup is not None and not at_setup.has_clean_base:
            reload_waiting = "the dock answered as a Clean Base"
            entry.async_on_unload(_cancel_reload)

    def _note_first_map() -> None:
        """A Smart Map saved after setup (4.9.2, #332): the map images, the
        room entities and the account menu were decided without it.

        ONCE PER START OF HOME ASSISTANT. A robot that reports its map only
        well after it connects does so after the reload too, and would
        otherwise be reloaded for as long as it runs."""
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


#: hass.data key: the entries reloaded for a map that came after setup.
_RELOADED_FOR_MAP = f"{DOMAIN}_reloaded_for_map"
_FIRST_MAP = "the robot reported its first saved map"

#: How long a robot whose Clean Base answered after setup must report no
#: mission before the entry is reloaded: longer than the mission end
#: (two end signals, seconds apart) and the first two cloud catch-ups after
#: it (cloud_catch_up.CLOUD_CATCHUP_FIRST_DELAY_SEC + _SECOND_DELAY_SEC, 690 s),
#: which a reload would cancel. The later asks of C12 (up to 2700 s) are
#: cancelled by this one reload when the report is that late: once per
#: installation, and the report then comes with the next mission. The wait starts on the dock: the
#: catch-up starts at the mission's end phase, at the latest when the
#: robot docks, so it is never later than the wait, even for a robot
#: that drops its cycle on the way home.
CLEAN_BASE_RELOAD_QUIET_SEC = 900


def _idle_on_the_dock(reported: Mapping[str, Any]) -> bool:
    """Whether the robot stands on its dock without a mission: no cycle
    (a mission reports one from its start, through recharges and bin
    evacuations, until `none` at the end) and a docked phase. A robot
    that ends its mission away from the dock waits until it is back."""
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
    """Keep a Prime robot's capabilities current from its status shadow."""
    status = data.prime_status_coordinator
    current = ((status.data if status is not None else None) or {}).get("ro-currentstate")
    sku = getattr(data.prime_serial_info if data is not None else None, "sku", None)
    fresh = compute(ConnectionType.CLOUD_ONLY, current, cloud=True, sku=sku)
    if fresh != data.capabilities:
        data.capabilities = fresh
    if data.capabilities_at_setup is None:
        data.capabilities_at_setup = data.capabilities


async def async_check_classification(hass: HomeAssistant, entry: RoombaConfigEntry) -> None:
    """At setup: compare with the last classification (E2). Never fails setup."""
    caps = entry.runtime_data.capabilities
    if caps is None:
        return
    try:
        await CapabilityStore(hass, entry.entry_id).async_check(entry, caps)
    except Exception:  # noqa: BLE001 - a classification note must not fail a setup
        _LOGGER.debug("Capabilities: classification check failed", exc_info=True)


# ── across versions (E2) ─────────────────────────────────────────────────────

_STORE_VERSION = 1

async def _forget_estcap_on_the_900_scale(hass: HomeAssistant, entry: RoombaConfigEntry) -> None:
    """An R6 or R11 robot leaves the 900 profile (4.7).

    The 900 profile divides estCap by 3.73 (1.87 for NiMH); the 600
    profile and no profile read it as mAh. A capacity baseline and the
    reading-to-reading noise learned on the 900 scale would put capacity
    retention near 373 % on the new one, so both are learned again from
    the next reading. The energy floor stays: on the new scale the
    reading is higher, so the floor never holds it back.
    """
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


#: Migrations for a classification that changed between two versions,
#: keyed by (field, old value, new value). Each gets hass and the entry
#: and runs once, at the first setup that sees the change.
MIGRATIONS: dict[tuple[str, str, str], Callable[[HomeAssistant, Any], Any]] = {
    ("profile", "900-series", "600-series"): _forget_estcap_on_the_900_scale,
    ("profile", "900-series", "none"): _forget_estcap_on_the_900_scale,
}


def _stored_view(caps: RobotCapabilities) -> dict[str, str]:
    """What the store keeps: what setup decides from, and the profile.

    No profile without an SKU: a robot that has not said what it is yet
    has not been classified, and the last profile seen stands.
    """
    view = caps.setup_view()
    if caps.sku_prefix is not None:
        view["profile"] = caps.profile.name if caps.profile is not None else "none"
    return view


def _before_the_store(caps: RobotCapabilities) -> dict[str, str]:
    """What a version without this store decided (up to 4.7.0b2), for a
    field the store has no record of yet.

    Only where it differs from today: every "R" SKU had the 900 profile.
    """
    return {"profile": "900-series"} if caps.sku_prefix == "r" else {}


def store_key(entry_id: str) -> str:
    return f"roomba_plus_capabilities_{entry_id}"


class CapabilityStore:
    """The last classification of one entry, to notice a change at setup."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._hass = hass
        self._store: Store[dict[str, str]] = Store(hass, _STORE_VERSION, store_key(entry_id))

    async def async_check(self, entry: Any, caps: RobotCapabilities) -> list[tuple[str, str, str]]:
        """Compare with the last setup, run what changed, keep the new one.

        Returns the changes, (field, old, new). The first setup with this
        store compares with what the version before it decided.
        """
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
        """Whether this entry's dock has answered as a Clean Base before."""
        known = await self._store.async_load()
        return isinstance(known, dict) and known.get(_CLEAN_BASE_SEEN) == "1"

    async def async_note_clean_base(self) -> None:
        """Remember that this entry's dock answered as a Clean Base."""
        known = await self._store.async_load()
        keep = dict(known) if isinstance(known, dict) else {}
        if keep.get(_CLEAN_BASE_SEEN) != "1":
            keep[_CLEAN_BASE_SEEN] = "1"
            await self._store.async_save(keep)


#: The stored mark of a Clean Base, beside the classification. A new key
#: in 4.8.6: 4.8.5 also marked a plain dock that reported a state in the
#: 300s (#286), and which marks were right cannot be told apart; a Clean
#: Base marks itself again the next time it answers.
_CLEAN_BASE_SEEN = "clean_base_answered"


async def async_recall_clean_base(
    hass: HomeAssistant, entry_id: str, reported: dict[str, Any]
) -> None:
    """At setup, before anything reads the dock: a silent Clean Base is
    still one (const.has_clean_base). Never fails a setup."""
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
    """For the diagnostics download: no SKU beyond its first letter, no profile."""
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
