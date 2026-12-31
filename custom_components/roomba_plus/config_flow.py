"""The dialogs: adding a robot, changing its entry, options.

Why: docs/development/dialogs.md
"""
from __future__ import annotations

from collections.abc import Mapping

import asyncio
import logging
import re
from typing import Any

# An ImportError here would only show as "Invalid handler specified". Guarded, the dialog
# loads and says that the library is the wrong one.
try:
    from roombapy import RoombaClient, RoombaInfo
    from roombapy.discovery import RoombaDiscovery
    from roombapy.getpassword import RoombaPassword

    ROOMBAPY_IMPORT_ERROR: str | None = None
except ImportError as _exc:  # pragma: no cover - depends on environment
    RoombaClient = RoombaInfo = RoombaDiscovery = RoombaPassword = None  # type: ignore[assignment,misc]
    ROOMBAPY_IMPORT_ERROR = str(_exc)
from roombapy_prime import CloudAccount, CloudError, count_associated_robots
import voluptuous as vol
from homeassistant.helpers.selector import (
    EntitySelector as SelectorEntitySelector,
    EntitySelectorConfig as SelectorEntitySelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from homeassistant.config_entries import (
    SOURCE_DHCP,
    SOURCE_IGNORE,
    SOURCE_INTEGRATION_DISCOVERY,
    SOURCE_ZEROCONF,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import discovery_flow
from homeassistant.helpers.typing import DiscoveryInfoType
from homeassistant.const import CONF_DELAY, CONF_HOST, CONF_NAME, CONF_PASSWORD
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo

from . import CannotConnect, _warm_tls_context, async_connect_or_timeout, async_disconnect_or_timeout
from .reported_state import loaded_data, roomba_reported_state
from . import cloud_errors, mqtt_session
from .cloud_account import async_login, async_offer, async_peek, robot_password_of
from .entity_cleanup import (
    async_remove_prime_only_entities,
    async_set_maintenance_diagnostics_hidden,
)
from . import capabilities
from .const import (
    CARE_GUIDE_ON_ERROR_CHOICES,
    SIGNAL_MAP_IMAGES_UPDATED,
    TROUBLESHOOTING_URL,
    CONF_BRUSH_HOURS,
    CONF_CARE_GUIDE_ON_ERROR,
    CONF_CLEAN_BASE_BAG_HOURS,
    CONF_FILTER_HOURS,
    CONF_HIDE_MAINTENANCE_DIAGNOSTICS,
    CONF_MAINTENANCE_CALENDAR,
    CONF_MAINTENANCE_OVERDUE_REPAIRS,
    CONF_MAINTENANCE_SOON,
    CONF_SIDE_BRUSH_HOURS,
    DEFAULT_CARE_GUIDE_ON_ERROR,
    DEFAULT_MAINTENANCE_CALENDAR,
    DEFAULT_MAINTENANCE_OVERDUE_REPAIRS,
    DEFAULT_MAINTENANCE_SOON,
    MAINTENANCE_SOON_SHARES,
    reports_local_pose,
    CONF_CORRELATION_ENTITIES,
    CONF_ROOM_SCHEDULE,
    ROOM_SCHEDULE_INTERVALS,
    ROOM_SCHEDULE_LEARNED,
    CONF_AWAY_DELAY_MIN,
    CONF_BLID,
    CONF_BLOCKING_BEHAVIOR,
    CONF_BLOCKING_SENSORS,
    CONF_BLOCKING_TIMEOUT_MIN,
    CONF_CLEAN_DELAY_MIN,
    CONF_CONNECTION_TYPE,
    CONF_CONTINUOUS,
    CONF_DEMAND_CLEANING_ENABLED,
    CONF_DEMAND_MULTIPLIER,
    CONF_ENABLE_MAINTENANCE_LIST,
    CONF_CARE_REMINDERS,
    CONF_PETS,
    DEFAULT_CARE_REMINDERS,
    DEFAULT_PETS,
    CONF_ENABLE_SCHEDULE_CALENDAR,
    CONF_FLOOR,
    CONF_IROBOT_PASSWORD,
    CONF_IROBOT_USERNAME,
    CONF_LIVE_PATH_TURN,
    CONF_LIVE_POSITION_REQUESTS,
    DEFAULT_LIVE_PATH_TURN,
    LIVE_PATH_TURN_CHOICES,
    CONF_MAP_ENABLED,
    CONF_MAP_ROTATION,
    CONF_DOOR_WIDTH_CM,
    CONF_WALL_THICKNESS_CM,
    CONF_MAP_SCALE,
    CONF_MAP_SIZE_PX,
    CONF_PRIME_FAVORITE_BUTTONS,
    CONF_MAP_CLEAN_ZONES,
    CONF_MAP_KEEPOUT_ZONES,
    CONF_MAP_NOMOP_ZONES,
    CONF_MAP_ROOM_LABELS,
    CONF_REGION_SENSORS,
    CONF_OBSTACLE_REVIEW,
    CONF_RESEND_SWALLOWED,
    DEFAULT_OBSTACLE_REVIEW,
    DEFAULT_RESEND_SWALLOWED,
    CONF_PAUSE_TIMEOUT_MIN,
    DEFAULT_PAUSE_TIMEOUT_MIN,
    DEFAULT_REGION_SENSORS,
    CONF_PRESENCE_ENTITIES,
    CONF_PRESENCE_MODE,
    CONF_PRESENCE_SCHEDULING_ENABLED,
    CONF_SMART_ZONE_ALIASES,
    CONF_SMART_ZONE_HIDDEN,
    DEFAULT_AWAY_DELAY_MIN,
    DEFAULT_BLOCKING_BEHAVIOR,
    DEFAULT_BLOCKING_TIMEOUT_MIN,
    DEFAULT_CLEAN_DELAY_MIN,
    DEFAULT_CONTINUOUS,
    DEFAULT_DELAY,
    DEFAULT_ENABLE_MAINTENANCE_LIST,
    DEFAULT_ENABLE_SCHEDULE_CALENDAR,
    DEFAULT_LIVE_POSITION_REQUESTS,
    DEFAULT_MAP_ENABLED,
    DEFAULT_MAP_ROTATION,
    DEFAULT_DOOR_WIDTH_CM,
    DEFAULT_WALL_THICKNESS_CM,
    DEFAULT_MAP_SCALE,
    DEFAULT_MAP_SIZE_PX,
    DEFAULT_PRIME_FAVORITE_BUTTONS,
    DEFAULT_MAP_ROOM_LABELS,
    DEFAULT_MAP_ZONES,
    DEFAULT_PRESENCE_MODE,
    DOMAIN,
    ROOMBA_SESSION,
)
from .dirt_threshold_manager import TRIGGER_MULTIPLIER_DEFAULT
from .care_guides import (
    GUIDES,
    async_wording,
    context_for,
    get_care_guides,
    guide_entry,
    guide_id,
    irobot_link,
    language_for,
    page_anchor,
    when_text,
)
from .maintenance_model import LEVELS
from .obstacle_review import offers_obstacle_review
from .models import ConnectionType, MapCapability, RoombaConfigEntry, RoombaData
from .naming_map import naming_map_markdown
from .room_cleaning import smart_rooms_to_name
from .room_seg_store import RoomSegStore, area_field, area_number
from .todo import MaintenanceWording

_LOGGER = logging.getLogger(__name__)

#: The two option forms by option. Every option is in exactly one.
SETTINGS_SECTIONS: dict[str, frozenset[str]] = {
    "map": frozenset({
        "map_enabled", "live_position_requests", "live_path_turn",
        "map_size_px", "map_scale_mm_per_px", "map_rotation",
        "wall_thickness_cm", "door_width_cm", "map_room_labels",
        "map_clean_zones", "map_keepout_zones", "map_nomop_zones",
    }),
    "behavior": frozenset({
        "resend_swallowed_command", "pause_timeout_minutes",
        "prime_favorite_buttons", "enable_schedule_calendar",
        "region_sensors", "floor_label", "correlation_entities",
        "obstacle_review",
    }),
}

#: Minutes a robot may stand paused before it is sent home; 0 is off.
_PAUSE_MINUTES = vol.All(vol.Coerce(int), vol.Range(min=0, max=240))

#: The options a new robot starts with. In `data` too, or the first saved option would
#: reload the entry.
_NEW_INSTALL_OPTIONS: dict[str, Any] = {CONF_ENABLE_MAINTENANCE_LIST: True}

#: Classic only.
_MAINTENANCE_HOUR_OPTIONS: tuple[str, ...] = (
    CONF_FILTER_HOURS,
    CONF_BRUSH_HOURS,
    CONF_SIDE_BRUSH_HOURS,
    CONF_CLEAN_BASE_BAG_HOURS,
)


async def _async_check_cloud_login(
    hass: HomeAssistant, username: str, password: str
) -> tuple[CloudAccount | None, str | None]:
    """Log in with what the user typed: the account, or the form error that says why not.

    Why: docs/development/account.md#the-reason-is-a-text-not-the-librarys-words
    """
    try:
        account = await async_login(hass, username, password)
    except CloudError as exc:
        _LOGGER.debug("iRobot cloud login failed: %s (%s)", exc.reason, exc)
        return None, cloud_errors.flow_error(exc)
    return account, None


@callback
def _async_update_account_siblings(
    hass: HomeAssistant, source: RoombaConfigEntry, username: str, password: str
) -> int:
    """Give a new password to every entry that had the same address and the same old password,
    and reload them. Returns how many.

    Call it before the entry itself is updated: its data must still hold the old one.
    Why: docs/development/dialogs.md#one-new-password-for-all-robots
    """
    old_username = source.data.get(CONF_IROBOT_USERNAME)
    old_password = source.data.get(CONF_IROBOT_PASSWORD)
    if not (isinstance(old_username, str) and isinstance(old_password, str)
            and old_username and old_password):
        return 0
    old_key = old_username.strip().casefold()
    if username.strip().casefold() != old_key or old_password == password:
        return 0
    followed = 0
    for entry in hass.config_entries.async_entries(DOMAIN):
        if entry.entry_id == source.entry_id or entry.source == SOURCE_IGNORE:
            continue
        their_username = entry.data.get(CONF_IROBOT_USERNAME)
        if not isinstance(their_username, str) or their_username.strip().casefold() != old_key:
            continue
        if entry.data.get(CONF_IROBOT_PASSWORD) != old_password:
            continue
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_IROBOT_USERNAME: username, CONF_IROBOT_PASSWORD: password},
        )
        hass.config_entries.async_schedule_reload(entry.entry_id)
        followed += 1
    if followed:
        _LOGGER.info(
            "iRobot account credentials changed: %d other robot(s) of the "
            "same account follow", followed,
        )
    return followed


def _robots_of(account: CloudAccount | None) -> dict[str, Any]:
    """The login's robots by their id: name, SKU, local password. Empty for anything else."""
    if account is None:
        return {}
    robots = account.login_result.raw.get("robots")
    return robots if isinstance(robots, dict) else {}


async def _async_why_no_robots(account: CloudAccount | None) -> str:
    """The abort reason for a login that listed no robots.

    Only counts go to the log. When the list of devices cannot be read, the login alone decides.
    Why: docs/development/dialogs.md#an-empty-account-says-why
    """
    if account is None:
        return "no_robots_on_account"
    result = account.login_result
    conflicted = getattr(result, "conflicted_robots", ())
    conflicted_count = len(conflicted) if isinstance(conflicted, tuple) else 0
    users = getattr(result, "conflicted_user_count", None)
    users_count = users if isinstance(users, int) and not isinstance(users, bool) else 0
    associated: int | None = None
    if not (conflicted_count or users_count > 0):
        try:
            associated = count_associated_robots(await account.get_associated_robots_raw())
        except CloudError as exc:
            _LOGGER.debug("iRobot cloud: device list not available: %s", exc.reason)
    _LOGGER.debug(
        "iRobot cloud: the login listed no robots -- conflicted robots %d, "
        "other accounts %d, device list %s",
        conflicted_count, users_count, "unknown" if associated is None else associated,
    )
    if conflicted_count or users_count > 0:
        return "robots_owned_by_other_account"
    if associated:
        return "robots_not_in_login"
    return "no_robots_on_account"


_OTHER_ACCOUNT = "other_account"
_NO_ACCOUNT = "no_account"


ROOMBA_DISCOVERY_LOCK = "roomba_plus_discovery_lock"
ALL_ATTEMPTS = 2
HOST_ATTEMPTS = 6
ROOMBA_WAKE_TIME = 6

AUTH_HELP_URL_KEY = "auth_help_url"
AUTH_HELP_URL_VALUE = (
    "https://www.home-assistant.io/integrations/roomba/#retrieving-your-credentials"
)

DEFAULT_OPTIONS = {CONF_CONTINUOUS: DEFAULT_CONTINUOUS, CONF_DELAY: DEFAULT_DELAY}

# The two setup methods that are not a robot found on the network.
_SETUP_ACCOUNT = "account"
_SETUP_MANUAL = "manual"


def _is_prime_sku(sku: str | None) -> bool:
    """Whether roombapy-prime knows the SKU as Prime."""
    from roombapy_prime.auth import is_prime_sku  # noqa: PLC0415

    return bool(is_prime_sku(sku))


def _log_unknown_skus(devices: list[Any]) -> None:
    """Say that a robot with an unknown SKU can be added through the account.

    It is not in the list, which would look like a fault. A report is asked for after its setup.
    Why: docs/development/dialogs.md#an-unknown-robot-goes-through-the-account
    """
    if not devices:
        return
    listing = ", ".join(
        f"{getattr(d, 'robot_name', None) or 'unnamed'} (SKU {d.sku or 'not reported'})"
        for d in devices
    )
    _LOGGER.warning(
        "roomba_plus: %d robot(s) on this network have an SKU this version does not "
        "recognise: %s. They are not offered for local setup, because an unrecognised "
        "SKU is most likely a Prime-generation model — those cannot be set up locally. "
        "Use 'Set up with my iRobot account' instead.",
        len(devices), listing,
    )


def _is_classic_sku(sku: str | None) -> bool:
    """Whether the SKU is known as Classic. Not the opposite of _is_prime_sku: an SKU can be
    unknown to both.
    """
    from roombapy_prime.auth import is_classic_sku  # noqa: PLC0415

    return bool(is_classic_sku(sku))


def _goes_to_prime(sku: str | None) -> bool:
    """Whether a robot takes the Prime path: every SKU not known as Classic.

    Why: docs/development/dialogs.md#an-unknown-robot-goes-through-the-account
    """
    return not _is_classic_sku(sku)


def _connect_error(hass: HomeAssistant, blid: str | None) -> str:
    """The error for a robot that did not answer.

    Why: docs/development/dialogs.md#a-robot-can-be-held-by-the-built-in-integration
    """
    if blid:
        for entry in hass.config_entries.async_entries("roomba"):
            if (
                entry.unique_id == blid
                and entry.source != SOURCE_IGNORE
                and entry.disabled_by is None
            ):
                return "core_roomba_holds_robot"
    return "cannot_connect"


async def validate_input(
    hass: HomeAssistant, data: dict[str, Any]
) -> dict[str, Any]:
    """Connect with this data. Its name and client, or CannotConnect."""
    # Why: docs/development/home-assistant.md#nothing-slow-in-the-event-loop
    await hass.async_add_executor_job(_warm_tls_context)
    # Why: docs/development/dialogs.md#a-robot-can-be-held-by-the-built-in-integration
    mqtt_session.ensure_installed()
    roomba = RoombaClient(
        data[CONF_HOST],
        data[CONF_BLID],
        data[CONF_PASSWORD],
    )

    info = await async_connect_or_timeout(hass, roomba)
    await async_disconnect_or_timeout(hass, roomba)

    return {
        ROOMBA_SESSION: info[ROOMBA_SESSION],
        CONF_NAME: info[CONF_NAME],
        CONF_HOST: data[CONF_HOST],
    }


REST980_DOMAIN = "roomba_rest980"

#: The end of the unique id of a roomba_rest980 select: `{entry}_p_{room}_{r|z}_{map}`. The
#: room is digits only, so that a `_` in the map id does no harm.
_REST980_UID_RE = re.compile(r".*_p_(?P<rid>\d+)_(?P<kind>[rz])_(?P<pmap>.+)$")


def _resolve_current_pmap_id(state: dict[str, Any]) -> str:
    """The map in use, as far as the state says: the last command's, a schedule's, or the first
    one stored.
    """
    last = state.get("lastCommand", {})
    if last.get("pmap_id"):
        return str(last["pmap_id"])
    for entry in state.get("cleanSchedule2", []):
        cmd = entry.get("cmd", {})
        if cmd.get("pmap_id"):
            return str(cmd["pmap_id"])
    pmaps: list[dict[str, Any]] = state.get("pmaps", [])
    if pmaps:
        return next(iter(pmaps[0]), "")
    return ""


def _discover_rest980_rooms(
    hass: HomeAssistant, pmap_id: str | None = None
) -> dict[str, str]:
    """{room id: name} from the selects of roomba_rest980, for the rooms of `pmap_id`.

    Only reads. Empty also when its server was off at the last start: the selects do not exist then.
    Why: docs/development/dialogs.md#names-from-roomba_rest980-are-read-from-its-entities
    """
    rooms: dict[str, str] = {}
    rest980_entries = hass.config_entries.async_entries(REST980_DOMAIN)
    if not rest980_entries:
        return rooms

    ent_reg = er.async_get(hass)
    for entry in rest980_entries:
        for entity in er.async_entries_for_config_entry(ent_reg, entry.entry_id):
            if entity.domain != "select":
                continue
            state = hass.states.get(entity.entity_id)
            if state is None:
                continue
            room_data = state.attributes.get("room_data")
            if not isinstance(room_data, dict):
                continue
            uid = getattr(entity, "unique_id", None)
            match = _REST980_UID_RE.match(uid) if isinstance(uid, str) else None
            # A zone can have the number of a room.
            if _rest980_is_zone(match, state.attributes, room_data):
                continue
            # Two maps can have the same room numbers.
            if pmap_id and match is not None and match["pmap"] != pmap_id:
                continue
            rid = room_data.get("id")
            name = room_data.get("name")
            if rid and name:
                rooms[str(rid)] = str(name)
    return rooms


def _rest980_is_zone(
    match: re.Match[str] | None, attributes: Any, room_data: dict[str, Any]
) -> bool:
    """Whether a roomba_rest980 select is a zone: by its unique id, else by the command it sends,
    else by its cloud data.
    """
    if match is not None:
        return match["kind"] == "z"
    room_json = attributes.get("room_json") if hasattr(attributes, "get") else None
    if isinstance(room_json, dict) and room_json.get("type") in ("rid", "zid"):
        return bool(room_json["type"] == "zid")
    return "zone_type" in room_data and "region_type" not in room_data


async def _maintenance_levels(hass: HomeAssistant) -> dict[str, str]:
    """The maintenance levels in Home Assistant's language; empty when unreadable."""
    from homeassistant.helpers.translation import async_get_translations  # noqa: PLC0415

    try:
        table = await async_get_translations(hass, hass.config.language, "entity", {DOMAIN})
    except Exception:  # noqa: BLE001 -- the raw level then
        return {}
    prefix = f"component.{DOMAIN}.entity.sensor.maintenance_status.state."
    return {
        key[len(prefix):]: text for key, text in table.items()
        if key.startswith(prefix) and isinstance(text, str)
    }


class RoombaPlusConfigFlow(ConfigFlow, domain=DOMAIN):
    """Adding a robot, and changing the address or password of its entry."""

    VERSION = 25

    # Class-level as well: some tests build the flow without its constructor.
    # Where the known_account step goes on: "account" (choice of robots) or "local" (paired).
    _known_account_for: str = "account"
    _skip_known_account: bool = False
    _preferred_account: str | None = None
    _tried_account_link: bool = False
    _discovered: dict[str, Any] = {}
    #: From an account, and not yet tried on the robot.
    _account_password_unverified: bool = False
    _account_error: str | None = None

    def __init__(self) -> None:
        """Initialise the flow."""
        self.name: str | None = None
        self.blid: str = ""
        self.host: str | None = None
        self.discovered_robots: dict[str, RoombaInfo] = {}
        self._pending_config: dict[str, Any] = {}
        self._prime_account_username: str = ""
        self._prime_account_password: str = ""
        self._prime_account_robots: dict[str, Any] = {}
        self._prime_selected_blid: str | None = None
        # Goes to the entry, so that its setup need not log in again.
        self._prime_account: CloudAccount | None = None
        #: By address and password: one login serves every step.
        self._flow_accounts: dict[str, CloudAccount] = {}
        self._discovered = {}

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: RoombaConfigEntry,
    ) -> RoombaPlusOptionsFlow:
        """Return the options flow handler for this config entry."""
        return RoombaPlusOptionsFlow()


    async def async_step_zeroconf(
        self, discovery_info: ZeroconfServiceInfo
    ) -> ConfigFlowResult:
        """Handle Zeroconf discovery."""
        return await self._async_step_discovery(
            discovery_info.host,
            discovery_info.hostname.lower().removesuffix(".local."),
        )

    async def async_step_dhcp(
        self, discovery_info: DhcpServiceInfo
    ) -> ConfigFlowResult:
        """Handle DHCP discovery."""
        return await self._async_step_discovery(
            discovery_info.ip, discovery_info.hostname
        )

    async def _async_step_discovery(
        self, ip_address: str, hostname: str
    ) -> ConfigFlowResult:
        """Shared handler for DHCP and Zeroconf discovery."""
        self._async_abort_entries_match({CONF_HOST: ip_address})

        if not hostname.startswith(("irobot-", "roomba-")):
            return self.async_abort(reason="not_irobot_device")

        self.host = ip_address
        self.blid = _async_blid_from_hostname(hostname)
        await self.async_set_unique_id(self.blid)
        self._abort_if_unique_id_configured(updates={CONF_HOST: ip_address})

        # A robot can announce a shortened name.
        for progress in self._async_in_progress():
            # The key can be there with None.
            flow_unique_id = progress["context"].get("unique_id") or ""
            # An "Add integration" without a robot yet: every id starts with "", which would end it.
            if not flow_unique_id:
                continue
            if flow_unique_id.startswith(self.blid):
                return self.async_abort(reason="short_blid")
            if self.blid.startswith(flow_unique_id):
                self.hass.config_entries.flow.async_abort(progress["flow_id"])

        self.context["title_placeholders"] = {
            "host": self.host,
            "name": self.blid,
        }
        return await self.async_step_user()


    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose the account, a Classic robot found on the network, or an address by hand.

        A found robot goes on directly: Classic to its pairing, any other to the account.
        Why: docs/development/dialogs.md#the-account-comes-first
        """
        if ROOMBAPY_IMPORT_ERROR is not None:
            return self.async_abort(
                reason="wrong_roombapy",
                description_placeholders={
                    "error": ROOMBAPY_IMPORT_ERROR,
                    "troubleshooting_url": TROUBLESHOOTING_URL,
                },
            )

        if user_input is not None:
            chosen = user_input.get(CONF_HOST)
            if chosen == _SETUP_ACCOUNT:
                return await self.async_step_prime_account()
            if not chosen or chosen == _SETUP_MANUAL:
                return await self.async_step_manual()
            if chosen in self.discovered_robots:
                self.host = chosen
                return await self._async_start_link()

        already_configured = self._async_current_ids(False)
        devices = await _async_discover_roombas(self.hass, self.host)

        if devices:
            self.discovered_robots = {
                device.ip: device
                for device in devices
                if device.blid not in already_configured and _is_classic_sku(device.sku)
            }

            self._unknown_sku_devices = [
                device
                for device in devices
                if device.blid not in already_configured
                and not _is_classic_sku(device.sku)
                and not _is_prime_sku(device.sku)
            ]
            _log_unknown_skus(self._unknown_sku_devices)

        if self.host and self.host in self.discovered_robots:
            self.context["title_placeholders"] = {
                "host": self.host,
                "name": self.discovered_robots[self.host].robot_name,
            }
            return await self._async_start_link()

        # Found on the network, but it cannot be connected there.
        if self.host and devices:
            matching = next((d for d in devices if d.ip == self.host), None)
            if matching is not None and _goes_to_prime(matching.sku):
                return await self.async_step_prime_account()

        # The first and the last get their words from the translations.
        methods = [
            SelectOptionDict(value=_SETUP_ACCOUNT, label=_SETUP_ACCOUNT),
            *(
                SelectOptionDict(value=device.ip, label=f"{device.robot_name} ({device.ip})")
                for device in devices
                if device.blid not in already_configured and not _goes_to_prime(device.sku)
            ),
            SelectOptionDict(value=_SETUP_MANUAL, label=_SETUP_MANUAL),
        ]

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({
                vol.Optional(CONF_HOST): SelectSelector(
                    SelectSelectorConfig(
                        options=methods,
                        mode=SelectSelectorMode.LIST,
                        translation_key="setup_method",
                    )
                ),
            }),
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle manual host entry (no auto-discovery)."""
        if user_input is None:
            return self.async_show_form(
                step_id="manual",
                description_placeholders={AUTH_HELP_URL_KEY: AUTH_HELP_URL_VALUE},
                data_schema=vol.Schema(
                    {vol.Required(CONF_HOST, default=self.host): str}
                ),
            )

        self._async_abort_entries_match({CONF_HOST: user_input[CONF_HOST]})
        self.host = user_input[CONF_HOST]

        devices = await _async_discover_roombas(self.hass, self.host)
        if not devices:
            return self.async_abort(reason="cannot_connect")

        self.blid = devices[0].blid
        self.name = devices[0].robot_name

        await self.async_set_unique_id(self.blid, raise_on_progress=False)
        self._abort_if_unique_id_configured()
        return await self.async_step_link()

    async def _async_start_link(self) -> ConfigFlowResult:
        """The setup methods for a robot found on the network."""
        assert self.host
        device = self.discovered_robots[self.host]
        self.blid = device.blid
        self.name = device.robot_name
        await self.async_set_unique_id(self.blid, raise_on_progress=False)
        self._abort_if_unique_id_configured()
        if self.source in (SOURCE_DHCP, SOURCE_ZEROCONF):
            if self._known_accounts():
                linked = await self._async_link_via_known_account()
                if linked is not None:
                    return linked
            return await self.async_step_link_method()
        return await self.async_step_link()

    async def async_step_link_method(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """How to get this robot's local password."""
        if user_input is not None:
            method = user_input["link_method"]
            if method == "account":
                return await self.async_step_prime_account()
            if method == "password":
                return await self.async_step_link_manual()
            return await self.async_step_link()

        return self.async_show_form(
            step_id="link_method",
            data_schema=vol.Schema({
                vol.Required("link_method"): SelectSelector(
                    SelectSelectorConfig(
                        options=["account", "password", "button"],
                        mode=SelectSelectorMode.LIST,
                        translation_key="link_method",
                    )
                ),
            }),
            description_placeholders={CONF_NAME: self.name or self.blid},
        )


    async def async_step_prime_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Log in to the iRobot account."""
        if user_input is None and not self._skip_known_account and self._known_accounts():
            self._known_account_for = "account"
            return await self.async_step_known_account()

        errors: dict[str, str] = {}
        if user_input is None and self._account_error:
            errors["base"] = self._account_error
            self._account_error = None

        if user_input is not None:
            username = user_input.get(CONF_IROBOT_USERNAME, "").strip()
            password = user_input.get(CONF_IROBOT_PASSWORD, "").strip()
            if not username or not password:
                # An empty field is submitted too. Here it is no way to skip.
                errors["base"] = "cloud_credentials_rejected"
            elif username and password:
                account, error = await self._async_login(username, password)
                if account is None:
                    errors["base"] = error or "cloud_unknown"
                else:
                    self._use_account(username, password, account)
                    return await self._async_continue_with_account()

        return self.async_show_form(
            step_id="prime_account",
            data_schema=vol.Schema({
                vol.Required(CONF_IROBOT_USERNAME, default=""): str,
                vol.Required(CONF_IROBOT_PASSWORD, default=""): str,
            }),
            errors=errors,
        )

    async def async_step_prime_robot_picker(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose one of the account's robots. Those already set up are named in the text, so that
        none seems to be missing.

        Why: docs/development/dialogs.md#one-dialog-adds-one-robot
        """
        already_configured = self._async_current_ids(False)
        candidates = {
            blid: info
            for blid, info in self._prime_account_robots.items()
            if blid not in already_configured
        }

        if not self._prime_account_robots:
            return self.async_abort(
                reason=await _async_why_no_robots(self._prime_account)
            )
        if not candidates:
            return self.async_abort(reason="no_new_robots_found")

        if user_input is not None:
            self._prime_selected_blid = user_input[CONF_BLID]
            # Another flow can have added it since the form was shown.
            info = candidates.get(self._prime_selected_blid)
            if info is None:
                return self.async_abort(reason="already_configured")
            if _goes_to_prime(info.get("sku")):
                return await self._async_create_prime_entry(self._prime_selected_blid, info)
            return await self.async_step_prime_classic_ip()

        choices = {
            blid: (
                f"{info.get('name') or blid} — "
                f"{'V4/Prime' if _goes_to_prime(info.get('sku')) else 'Classic'} "
                f"({info.get('sku') or '?'})"
            )
            for blid, info in candidates.items()
        }
        configured = [
            str(info.get("name") or blid)
            for blid, info in self._prime_account_robots.items()
            if blid in already_configured and isinstance(info, dict)
        ]
        return self.async_show_form(
            step_id="prime_robot_picker",
            data_schema=vol.Schema({vol.Required(CONF_BLID): vol.In(choices)}),
            description_placeholders={"configured": ", ".join(configured) or "–"},
        )


    def _known_accounts(self) -> dict[str, tuple[str, str]]:
        """The accounts other entries use, by address: (address, password).

        When two passwords differ, that of a loaded entry counts: it is the one that works.
        """
        known: dict[str, tuple[str, str]] = {}
        for entry in self._async_current_entries(include_ignore=False):
            username = entry.data.get(CONF_IROBOT_USERNAME)
            password = entry.data.get(CONF_IROBOT_PASSWORD)
            if not (isinstance(username, str) and isinstance(password, str)
                    and username and password):
                continue
            key = username.strip().casefold()
            if key not in known or entry.state is ConfigEntryState.LOADED:
                known[key] = (username, password)
        return known

    async def _async_login(
        self, username: str, password: str
    ) -> tuple[CloudAccount | None, str | None]:
        """_async_check_cloud_login, once per account and flow."""
        if "_flow_accounts" not in self.__dict__:   # a flow built by hand in a test
            self._flow_accounts = {}
        # By password too: the same address can be typed with another one.
        key = f"{username.strip().casefold()}\0{password}"
        cached = self._flow_accounts.get(key)
        if cached is not None:
            return cached, None
        account, error = await _async_check_cloud_login(self.hass, username, password)
        if account is not None:
            self._flow_accounts[key] = account
        return account, error

    def _use_account(self, username: str, password: str, account: CloudAccount) -> None:
        """The account the rest of the flow works with."""
        self._prime_account_username = username
        self._prime_account_password = password
        self._prime_account_robots = _robots_of(account)
        self._prime_account = account

    async def async_step_known_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the accounts other entries use, instead of typing one again.

        It still logs in: only a new login lists a robot added since. After pairing over the network
        it stands in for the optional account form, and "no cloud" stays a choice.
        """
        known = self._known_accounts()
        local = self._known_account_for == "local"
        errors: dict[str, str] = {}

        if user_input is not None:
            if local and self._account_password_unverified:
                refused = await self._async_verify_account_password()
                if refused is not None:
                    return refused
            choice = str(user_input.get("account", ""))
            if local and choice == _NO_ACCOUNT:
                return self._async_create_local_entry(None, None, None)
            creds = known.get(choice.strip().casefold())
            if creds is None:
                self._skip_known_account = True
                if local:
                    return await self.async_step_cloud_credentials()
                return await self.async_step_prime_account()
            username, password = creds
            account, error = await self._async_login(username, password)
            if account is None:
                errors["base"] = error or "cloud_unknown"
            elif local:
                return self._async_create_local_entry(username, password, account)
            else:
                self._use_account(username, password, account)
                return await self._async_continue_with_account()

        options = [SelectOptionDict(value=u, label=u) for u, _p in known.values()]
        options.append(SelectOptionDict(value=_OTHER_ACCOUNT, label=_OTHER_ACCOUNT))
        if local:
            options.append(SelectOptionDict(value=_NO_ACCOUNT, label=_NO_ACCOUNT))
        preferred = (self._preferred_account or "").strip().casefold()
        default = known[preferred][0] if preferred in known else options[0]["value"]
        return self.async_show_form(
            step_id="known_account",
            data_schema=vol.Schema({
                vol.Required("account", default=default): SelectSelector(
                    SelectSelectorConfig(
                        options=options,
                        mode=SelectSelectorMode.LIST,
                        translation_key="known_account",
                    )
                ),
            }),
            errors=errors,
        )

    @callback
    def _announce_other_robots(
        self, account: CloudAccount | None, username: str, created_blid: str
    ) -> None:
        """Every other robot of the account appears under "Discovered".

        Not from a flow such a card started, which would announce the same robots again.
        Why: docs/development/dialogs.md#one-dialog-adds-one-robot
        """
        if account is None or self.source == SOURCE_INTEGRATION_DISCOVERY:
            return
        taken = self._async_current_ids(include_ignore=True)
        for blid, info in _robots_of(account).items():
            if blid == created_blid or blid in taken or not isinstance(info, dict):
                continue
            discovery_flow.async_create_flow(
                self.hass,
                DOMAIN,
                context={"source": SOURCE_INTEGRATION_DISCOVERY},
                data={
                    CONF_BLID: blid,
                    CONF_NAME: str(info.get("name") or blid),
                    "sku": str(info.get("sku") or ""),
                    CONF_IROBOT_USERNAME: username,
                },
            )

    async def async_step_integration_discovery(
        self, discovery_info: DiscoveryInfoType
    ) -> ConfigFlowResult:
        """Another robot of an account just set up."""
        blid = str(discovery_info[CONF_BLID])
        await self.async_set_unique_id(blid)
        self._abort_if_unique_id_configured()
        self._discovered = dict(discovery_info)
        self.blid = blid
        self.name = str(discovery_info.get(CONF_NAME) or blid)
        self.context["title_placeholders"] = {CONF_NAME: self.name}
        return await self.async_step_integration_discovery_confirm()

    async def async_step_integration_discovery_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add this robot of the account, with the password an entry uses now.

        Without such an entry, ask for the account.
        """
        errors: dict[str, str] = {}
        username = str(self._discovered.get(CONF_IROBOT_USERNAME) or "")
        if user_input is not None:
            creds = self._known_accounts().get(username.strip().casefold())
            if creds is None:
                self._skip_known_account = True
                return await self.async_step_prime_account()
            username, password = creds
            account: CloudAccount | None = async_peek(self.hass, username, password)
            if account is None or self.blid not in _robots_of(account):
                account, error = await self._async_login(username, password)
                if account is None:
                    # Not the same button again: each click would try the same password on an account that may be
                    # locked.
                    self._skip_known_account = True
                    self._account_error = error or "cloud_unknown"
                    return await self.async_step_prime_account()
            self._use_account(username, password, account)
            return await self._async_add_discovered()

        sku = str(self._discovered.get("sku") or "")
        self._set_confirm_only()
        return self.async_show_form(
            step_id="integration_discovery_confirm",
            errors=errors,
            description_placeholders={
                CONF_NAME: self.name or self.blid,
                "model": sku or "?",
                "account": username,
            },
        )

    async def _async_continue_with_account(self) -> ConfigFlowResult:
        """To the choice of robots, or to the one robot this flow is for.

        Why: docs/development/dialogs.md#one-dialog-adds-one-robot
        """
        if self.source in (SOURCE_INTEGRATION_DISCOVERY, SOURCE_DHCP, SOURCE_ZEROCONF):
            return await self._async_add_discovered()
        return await self.async_step_prime_robot_picker()

    async def _async_add_discovered(self) -> ConfigFlowResult:
        """Add the robot this flow is for."""
        info = self._prime_account_robots.get(self.blid)
        if not isinstance(info, dict):
            return self.async_abort(reason="robot_not_on_account")
        self._prime_selected_blid = self.blid
        if _goes_to_prime(info.get("sku")):
            return await self._async_create_prime_entry(self.blid, info)
        return await self.async_step_prime_classic_ip()

    async def _async_verify_account_password(self) -> ConfigFlowResult | None:
        """Try the account's password on the robot, once the user has answered.

        None when it is accepted, else the HOME button step with the reason.
        """
        self._account_password_unverified = False
        try:
            result = await validate_input(self.hass, self._pending_config)
        except CannotConnect:
            _LOGGER.debug(
                "Robot %s did not accept the password from the iRobot "
                "account; falling back to the HOME button", self.blid,
            )
            self._pending_config = {}
            # Busy with the built-in integration, the HOME button would not help.
            held = _connect_error(self.hass, self.blid)
            return self.async_show_form(
                step_id="link",
                description_placeholders={CONF_NAME: self.name or self.blid},
                errors={
                    "base": held if held != "cannot_connect" else "account_password_refused"
                },
            )
        self.name = self.name or result[CONF_NAME]
        return None

    async def _async_link_via_known_account(self) -> ConfigFlowResult | None:
        """Take the password of a found robot from a login an entry holds.

        No request here, to the cloud or the robot: this runs without a click.
        Why: docs/development/dialogs.md#a-robot-that-is-found-costs-no-login
        """
        self._tried_account_link = True
        for username, password in self._known_accounts().values():
            info = _robots_of(async_peek(self.hass, username, password)).get(self.blid)
            robot_password = info.get("password") if isinstance(info, dict) else None
            if not robot_password:
                continue
            self._pending_config = {
                CONF_HOST: self.host,
                CONF_BLID: self.blid,
                CONF_PASSWORD: robot_password,
                **DEFAULT_OPTIONS,
            }
            self._account_password_unverified = True
            self._preferred_account = username
            return await self.async_step_cloud_credentials()
        return None

    @callback
    def _async_create_local_entry(
        self,
        username: str | None,
        password: str | None,
        account: CloudAccount | None,
    ) -> ConfigFlowResult:
        """The entry of a local robot, with or without an account."""
        config = dict(self._pending_config)
        if username and password:
            config[CONF_IROBOT_USERNAME] = username
            config[CONF_IROBOT_PASSWORD] = password
            if account is not None:
                async_offer(self.hass, account, username, password)
                self._announce_other_robots(account, username, str(config.get(CONF_BLID, "")))
        config.update(_NEW_INSTALL_OPTIONS)
        return self.async_create_entry(
            title=self.name or "Roomba+", data=config, options=dict(_NEW_INSTALL_OPTIONS),
        )

    @callback
    def _offer_account(self) -> None:
        """Hand this flow's login to the entry it is about to create."""
        if self._prime_account is not None:
            async_offer(
                self.hass, self._prime_account,
                self._prime_account_username, self._prime_account_password,
            )

    async def _async_create_prime_entry(
        self, blid: str, info: dict[str, Any]
    ) -> ConfigFlowResult:
        """The entry of a robot reached through the cloud. The login has succeeded; whether the
        connection does shows at setup.
        """
        await self.async_set_unique_id(blid, raise_on_progress=False)
        self._abort_if_unique_id_configured()
        self._offer_account()
        self._announce_other_robots(self._prime_account, self._prime_account_username, blid)
        return self.async_create_entry(
            title=info.get("name") or blid,
            data={
                CONF_CONNECTION_TYPE: ConnectionType.CLOUD_ONLY.value,
                CONF_BLID: blid,
                CONF_IROBOT_USERNAME: self._prime_account_username,
                CONF_IROBOT_PASSWORD: self._prime_account_password,
                **_NEW_INSTALL_OPTIONS,
            },
            options=dict(_NEW_INSTALL_OPTIONS),
        )

    async def async_step_prime_classic_ip(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Find the address of a Classic robot from the account by its id, or ask for it.

        Why: docs/development/dialogs.md#the-account-comes-first
        """
        assert self._prime_selected_blid is not None
        blid = self._prime_selected_blid
        info = self._prime_account_robots[blid]
        password = info.get("password")
        errors: dict[str, str] = {}

        await self.async_set_unique_id(blid, raise_on_progress=False)
        self._abort_if_unique_id_configured()

        if not password:
            return self.async_abort(reason="prime_classic_password_missing")

        if user_input is not None:
            host = user_input[CONF_HOST]
        elif self.host and self.blid == blid and self.source in (SOURCE_DHCP, SOURCE_ZEROCONF):
            host = self.host
        else:
            devices = await _async_discover_roombas(self.hass, None)
            matched = next((d for d in devices if d.blid == blid), None)
            if matched is None:
                return self.async_show_form(
                    step_id="prime_classic_ip",
                    data_schema=vol.Schema({vol.Required(CONF_HOST): str}),
                    description_placeholders={CONF_NAME: info.get("name") or blid},
                )
            host = matched.ip

        config = {
            CONF_HOST: host,
            CONF_BLID: blid,
            CONF_PASSWORD: password,
            **DEFAULT_OPTIONS,
        }
        try:
            result = await validate_input(self.hass, config)
        except CannotConnect:
            errors["base"] = _connect_error(self.hass, blid)
            return self.async_show_form(
                step_id="prime_classic_ip",
                data_schema=vol.Schema({vol.Required(CONF_HOST, default=host): str}),
                errors=errors,
                description_placeholders={CONF_NAME: info.get("name") or blid},
            )

        self.blid = blid
        self.name = result[CONF_NAME]
        # The account stays with the robot. The options can switch the cloud off.
        self._pending_config = config
        return self._async_create_local_entry(
            self._prime_account_username, self._prime_account_password, self._prime_account
        )

    async def async_step_link(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Get the password by the HOME button, unless an account an entry uses has it."""
        if user_input is None:
            if not self._tried_account_link and self._known_accounts():
                linked = await self._async_link_via_known_account()
                if linked is not None:
                    return linked
            return self.async_show_form(
                step_id="link",
                description_placeholders={CONF_NAME: self.name or self.blid},
            )

        assert self.host
        # Why: docs/development/home-assistant.md#nothing-slow-in-the-event-loop
        await self.hass.async_add_executor_job(_warm_tls_context)
        roomba_pw = RoombaPassword(self.host)

        try:
            password = await roomba_pw.get_password()
        except OSError:
            return await self.async_step_link_manual()

        if not password:
            return await self.async_step_link_manual()

        config = {
            CONF_HOST: self.host,
            CONF_BLID: self.blid,
            CONF_PASSWORD: password,
            **DEFAULT_OPTIONS,
        }

        if not self.name:
            try:
                info = await validate_input(self.hass, config)
            except CannotConnect:
                return self.async_abort(reason=_connect_error(self.hass, self.blid))
            self.name = info[CONF_NAME]

        assert self.name
        self._pending_config = config
        return await self.async_step_cloud_credentials()

    async def async_step_link_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Type the local password, at once or after the button failed."""
        errors: dict[str, str] = {}

        if user_input is not None:
            config = {
                CONF_HOST: self.host,
                CONF_BLID: self.blid,
                CONF_PASSWORD: user_input[CONF_PASSWORD],
                **DEFAULT_OPTIONS,
            }
            try:
                info = await validate_input(self.hass, config)
            except CannotConnect:
                errors["base"] = _connect_error(self.hass, self.blid)
            else:
                self.name = info[CONF_NAME]
                self._pending_config = config
                return await self.async_step_cloud_credentials()

        return self.async_show_form(
            step_id="link_manual",
            description_placeholders={AUTH_HELP_URL_KEY: AUTH_HELP_URL_VALUE},
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            errors=errors,
        )

    async def async_step_cloud_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Optional iRobot account credentials for cloud features.

        Skipping leaves cloud_coordinator disabled — all local MQTT
        functionality continues to work normally.
        """

        if user_input is None and not self._skip_known_account and self._known_accounts():
            self._known_account_for = "local"
            return await self.async_step_known_account()

        errors: dict[str, str] = {}

        if user_input is not None:
            username = user_input.get(CONF_IROBOT_USERNAME, "").strip()
            password = user_input.get(CONF_IROBOT_PASSWORD, "").strip()
            if not (username and password):
                return self._async_create_local_entry(None, None, None)
            account, error = await self._async_login(username, password)
            if account is None:
                errors["base"] = error or "cloud_unknown"
            else:
                return self._async_create_local_entry(username, password, account)

        return self.async_show_form(
            step_id="cloud_credentials",
            data_schema=vol.Schema({
                vol.Optional(CONF_IROBOT_USERNAME, default=""): str,
                vol.Optional(CONF_IROBOT_PASSWORD, default=""): str,
            }),
            errors=errors,
            description_placeholders={},
        )


    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address or password. Only for the same robot, and only when it answers."""
        errors: dict[str, str] = {}
        current = self._get_reconfigure_entry()

        if user_input is not None:
            new_host     = user_input[CONF_HOST].strip()
            new_password = str(user_input.get(CONF_PASSWORD) or "").strip()
            if not new_password:
                fetched, error = await self._async_robot_password_from_account(current)
                if fetched is None:
                    errors["base"] = error or "cloud_unknown"
                else:
                    new_password = fetched

            if not errors:
                config = {
                    **current.data,
                    CONF_HOST:     new_host,
                    CONF_PASSWORD: new_password,
                    **DEFAULT_OPTIONS,
                }
                try:
                    await validate_input(self.hass, config)
                except CannotConnect:
                    errors["base"] = _connect_error(
                        self.hass, current.data.get(CONF_BLID)
                    )

            if not errors:
                data = {**current.data, CONF_HOST: new_host, CONF_PASSWORD: new_password}
                # Why: docs/development/dialogs.md#a-working-local-connection-makes-the-entry-local
                if current.data.get(CONF_CONNECTION_TYPE) == ConnectionType.CLOUD_ONLY.value:
                    data[CONF_CONNECTION_TYPE] = ConnectionType.LOCAL_PUSH.value
                    removed = async_remove_prime_only_entities(self.hass, current)
                    _LOGGER.info(
                        "Roomba+: the local connection works, this robot now "
                        "uses it instead of the cloud-only path (%d Prime-only "
                        "entities removed)", removed,
                    )
                self.hass.config_entries.async_update_entry(current, data=data)
                await self.hass.config_entries.async_reload(current.entry_id)
                return self.async_abort(reason="reconfigure_successful")

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema({
                vol.Required(CONF_HOST, default=current.data.get(CONF_HOST, "")): str,
                vol.Optional(CONF_PASSWORD, default=""): str,
            }),
            errors=errors,
            description_placeholders={
                "name": current.data.get(CONF_BLID, ""),
            },
        )

    async def _async_robot_password_from_account(
        self, entry: RoombaConfigEntry
    ) -> tuple[str | None, str | None]:
        """The robot's local password from the entry's account, or the form error that says why not.

        A login that is held and lists the robot is enough. The password is never logged.
        """
        username = entry.data.get(CONF_IROBOT_USERNAME)
        password = entry.data.get(CONF_IROBOT_PASSWORD)
        blid = str(entry.data.get(CONF_BLID) or "")
        if not (isinstance(username, str) and isinstance(password, str)
                and username and password):
            return None, "robot_password_needed"
        account: CloudAccount | None = async_peek(self.hass, username, password)
        if account is None or blid not in _robots_of(account):
            account, error = await self._async_login(username, password)
            if account is None:
                return None, error
        robot_password = robot_password_of(account, blid)
        if robot_password is None:
            return None, "robot_password_not_in_account"
        return robot_password, None


    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Home Assistant starts here when a login was rejected."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the new password, check it, and reload the entry with it."""
        errors: dict[str, str] = {}
        reauth_entry = self._get_reauth_entry()
        current_user = reauth_entry.data.get(CONF_IROBOT_USERNAME, "")

        if user_input is not None:
            username = user_input.get(CONF_IROBOT_USERNAME, "").strip()
            password = user_input.get(CONF_IROBOT_PASSWORD, "").strip()
            account, error = await _async_check_cloud_login(
                self.hass, username, password
            )
            if account is None:
                errors["base"] = error or "cloud_unknown"
            else:
                # The entry takes this login instead of making another.
                async_offer(self.hass, account, username, password)
                _async_update_account_siblings(
                    self.hass, reauth_entry, username, password
                )
                new_data = dict(reauth_entry.data)
                new_data[CONF_IROBOT_USERNAME] = username
                new_data[CONF_IROBOT_PASSWORD] = password
                return self.async_update_reload_and_abort(
                    reauth_entry, data=new_data,
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({
                vol.Required(CONF_IROBOT_USERNAME, default=current_user): str,
                vol.Required(CONF_IROBOT_PASSWORD): str,
            }),
            errors=errors,
            description_placeholders={
                "name": reauth_entry.data.get(CONF_BLID, ""),
                "current_user": current_user or "not configured",
            },
        )

def _wall_and_door_fields(options: Mapping[str, Any]) -> dict[Any, Any]:
    """Wall thickness and door width, in whole centimetres."""
    return {
        vol.Optional(
            CONF_WALL_THICKNESS_CM,
            default=int(options.get(CONF_WALL_THICKNESS_CM, DEFAULT_WALL_THICKNESS_CM)),
        ): vol.All(vol.Coerce(int), vol.Range(min=5, max=50)),
        vol.Optional(
            CONF_DOOR_WIDTH_CM,
            default=int(options.get(CONF_DOOR_WIDTH_CM, DEFAULT_DOOR_WIDTH_CM)),
        ): vol.All(vol.Coerce(int), vol.Range(min=50, max=250)),
    }


class RoombaPlusOptionsFlow(OptionsFlow):
    """What "Configure" opens."""

    def __init__(self) -> None:
        """Nothing chosen yet; each step hands its choice to the next."""
        self._care_guide: str | None = None
        self._editing_zone_id: str = ""
        self._pending_zone_ids: list[str] = []
        self._cloud_cred_errors: dict[str, str] = {}
        self._pending_cloud_creds: dict[str, str] = {}

    @property
    def _loaded_data(self) -> RoombaData:
        """The entry's runtime data; without it the dialog closes and says so.

        Why: docs/development/dialogs.md#the-entry-can-go-while-a-dialog-is-open
        """
        data: RoombaData | None = loaded_data(self.config_entry)
        if data is None:
            raise AbortFlow("integration_not_loaded")
        return data

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The menu of "Configure".

        Why: docs/development/dialogs.md#a-dialog-shows-what-works-on-this-robot
        """

        state = roomba_reported_state(self._loaded_data.roomba)
        data = self._loaded_data

        menu: list[str] = ["map_settings", "behavior_settings"]
        if data.map_capability in (MapCapability.EPHEMERAL, MapCapability.SMART):
            menu.append("cloud_credentials")

        menu.append("blocking_sensors")
        # A Prime robot has no `schedHold`; its schedules are switched off instead.
        if "schedHold" in state or data.prime_robot is not None:
            menu.append("presence_scheduling")
        # A Prime robot rates its rooms itself.
        if (data.map_capability == MapCapability.SMART and data.has_cloud) or (
            data.prime_robot is not None
        ):
            menu.append("demand_cleaning")
        # Rooms of the account only: no other ids are stable.
        if data.map_capability == MapCapability.SMART and data.has_cloud:
            menu.append("room_schedule")

        if self._rooms_menu():
            menu.append("rooms_menu")

        if data.maintenance is not None:
            menu.append("maintenance")

        if (
            data.map_capability == MapCapability.SMART
            and self.hass.config_entries.async_entries(REST980_DOMAIN)
        ):
            menu.append("rest980_migrate")

        return self.async_show_menu(
            step_id="init",
            menu_options=menu,
            description_placeholders={},
        )

    def _rooms_menu(self) -> list[str]:
        """The entries of "Rooms & zones"."""
        data = self._loaded_data
        entries: list[str] = []
        if data.map_capability in (MapCapability.EPHEMERAL, MapCapability.SMART):
            entries.extend(["rooms", "map_management"])
        # For a Smart Map robot without an account.
        if data.map_capability == MapCapability.SMART and data.prime_robot is None:
            entries.append("smart_zones_manual")
        return entries

    async def async_step_rooms_menu(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The menu "Rooms & zones"."""
        return self.async_show_menu(step_id="rooms_menu", menu_options=self._rooms_menu())

    async def async_step_rooms(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """To the naming form that fits the kind of map."""
        data = self._loaded_data
        if data.map_capability == MapCapability.SMART:
            return await self.async_step_smart_zones(user_input)
        return await self.async_step_zones(user_input)

    async def async_step_rest980_migrate(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Import the room names of roomba_rest980. A name given here stays.

        Why: docs/development/dialogs.md#names-from-roomba_rest980-are-read-from-its-entities
        """
        try:
            state = roomba_reported_state(self._loaded_data.roomba)
        except Exception:  # noqa: BLE001 - no state yet: import unfiltered
            state = {}
        current_pmap_id = (
            _resolve_current_pmap_id(state) if isinstance(state, dict) else ""
        )
        discovered = _discover_rest980_rooms(self.hass, current_pmap_id or None)
        existing_labels: dict[str, Any] = self.config_entry.options.get(
            "smart_zone_labels", {}
        )
        new_rooms = {
            rid: name for rid, name in discovered.items() if rid not in existing_labels
        }

        if user_input is not None:
            if not user_input.get("confirm_import", False) or not new_rooms:
                return self.async_create_entry(title="", data=self.config_entry.options)

            new_labels = dict(existing_labels)
            new_zone_data: dict[str, Any] = dict(
                self.config_entry.options.get("smart_zone_data", {})
            )
            for rid, name in new_rooms.items():
                new_labels[rid] = name
                new_zone_data[rid] = {"name": name, "pmap_id": current_pmap_id}

            new_options = dict(self.config_entry.options)
            new_options["smart_zone_labels"] = new_labels
            new_options["smart_zone_data"] = new_zone_data
            return self.async_create_entry(
                title="", data=new_options,
                description_placeholders={"room_count": str(len(new_rooms))},
            )

        if not discovered:
            return self.async_abort(reason="no_rest980_rooms_found")
        if not new_rooms:
            return self.async_abort(reason="rest980_rooms_already_imported")

        return self.async_show_form(
            step_id="rest980_migrate",
            data_schema=vol.Schema({
                vol.Required("confirm_import", default=True): bool,
            }),
            description_placeholders={
                "room_count": str(len(new_rooms)),
                "room_names": ", ".join(sorted(new_rooms.values())),
            },
        )

    async def async_step_map_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """How the maps are drawn."""
        return await self.async_step_settings(user_input, section="map")

    async def async_step_behavior_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """What Roomba+ does and offers."""
        return await self.async_step_settings(user_input, section="behavior")

    def _show_settings(self, schema: dict[Any, Any], section: str | None) -> ConfigFlowResult:
        """The settings form, or the options of one section of it."""
        if section is None:
            return self.async_show_form(step_id="settings", data_schema=vol.Schema(schema))
        keys = SETTINGS_SECTIONS[section]
        return self.async_show_form(
            step_id=f"{section}_settings",
            data_schema=vol.Schema({k: v for k, v in schema.items() if str(k) in keys}),
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None, section: str | None = None
    ) -> ConfigFlowResult:
        """Every option of the map and behavior forms, for each kind of robot its own.

        Why: docs/development/dialogs.md#a-dialog-shows-what-works-on-this-robot
        """
        from homeassistant.helpers import selector

        options = self.config_entry.options

        if self._loaded_data.connection_type == ConnectionType.CLOUD_ONLY:
            if user_input is not None:
                updated = dict(options)
                updated.update(user_input)
                return self.async_create_entry(title="", data=updated)
            return self._show_settings(
                    {
                        vol.Optional(
                            CONF_ENABLE_SCHEDULE_CALENDAR,
                            default=options.get(
                                CONF_ENABLE_SCHEDULE_CALENDAR, DEFAULT_ENABLE_SCHEDULE_CALENDAR
                            ),
                        ): bool,
                        # Why: docs/development/dialogs.md#two-options-are-off-for-a-reason
                        vol.Optional(
                            CONF_PRIME_FAVORITE_BUTTONS,
                            default=options.get(
                                CONF_PRIME_FAVORITE_BUTTONS,
                                DEFAULT_PRIME_FAVORITE_BUTTONS,
                            ),
                        ): bool,
                        vol.Optional(
                            CONF_REGION_SENSORS,
                            default=options.get(
                                CONF_REGION_SENSORS, DEFAULT_REGION_SENSORS
                            ),
                        ): bool,
                        vol.Optional(
                            CONF_RESEND_SWALLOWED,
                            default=options.get(
                                CONF_RESEND_SWALLOWED, DEFAULT_RESEND_SWALLOWED
                            ),
                        ): bool,
                        vol.Optional(
                            CONF_CORRELATION_ENTITIES,
                            default=options.get(CONF_CORRELATION_ENTITIES, []),
                        ): SelectorEntitySelector(
                            SelectorEntitySelectorConfig(domain="sensor", multiple=True)
                        ),
                        vol.Optional(
                            CONF_PAUSE_TIMEOUT_MIN,
                            default=options.get(
                                CONF_PAUSE_TIMEOUT_MIN, DEFAULT_PAUSE_TIMEOUT_MIN
                            ),
                        ): _PAUSE_MINUTES,
                        vol.Optional(
                            CONF_MAP_ROOM_LABELS,
                            default=options.get(
                                CONF_MAP_ROOM_LABELS,
                                DEFAULT_MAP_ROOM_LABELS,
                            ),
                        ): bool,
                        # Why: docs/development/dialogs.md#two-options-are-off-for-a-reason
                        vol.Optional(
                            CONF_MAP_CLEAN_ZONES,
                            default=options.get(
                                CONF_MAP_CLEAN_ZONES, DEFAULT_MAP_ZONES
                            ),
                        ): bool,
                        vol.Optional(
                            CONF_MAP_KEEPOUT_ZONES,
                            default=options.get(
                                CONF_MAP_KEEPOUT_ZONES, DEFAULT_MAP_ZONES
                            ),
                        ): bool,
                        vol.Optional(
                            CONF_MAP_NOMOP_ZONES,
                            default=options.get(
                                CONF_MAP_NOMOP_ZONES, DEFAULT_MAP_ZONES
                            ),
                        ): bool,
                        **_wall_and_door_fields(options),
                    },
                    section,
            )

        if user_input is not None:
            updated = dict(self.config_entry.options)
            updated.update(user_input)
            return self.async_create_entry(title="", data=updated)

        schema: dict[Any, Any] = {
            vol.Optional(
                CONF_MAP_ENABLED,
                default=options.get(CONF_MAP_ENABLED, DEFAULT_MAP_ENABLED),
            ): bool,
        }
        # Not for a robot that sends its position, nor without a map to draw it on.
        if options.get(
            CONF_MAP_ENABLED, DEFAULT_MAP_ENABLED
        ) and self._robot_reports_no_pose():
            schema[
                vol.Optional(
                    CONF_LIVE_POSITION_REQUESTS,
                    default=options.get(
                        CONF_LIVE_POSITION_REQUESTS, DEFAULT_LIVE_POSITION_REQUESTS
                    ),
                )
            ] = bool
            # "auto" reads the turn from the map; an angle is for a robot where that is wrong.
            schema[
                vol.Optional(
                    CONF_LIVE_PATH_TURN,
                    default=str(
                        options.get(CONF_LIVE_PATH_TURN, DEFAULT_LIVE_PATH_TURN)
                    ),
                )
            ] = selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[*LIVE_PATH_TURN_CHOICES],
                    translation_key="live_path_turn",
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )
            )
        schema.update(
            {
                vol.Optional(
                    CONF_MAP_SIZE_PX,
                    default=options.get(CONF_MAP_SIZE_PX, DEFAULT_MAP_SIZE_PX),
                ): vol.All(int, vol.Range(min=400, max=1200)),
                vol.Optional(
                    CONF_MAP_SCALE,
                    default=float(options.get(CONF_MAP_SCALE, DEFAULT_MAP_SCALE)),
                ): vol.All(vol.Coerce(float), vol.Range(min=5.0, max=30.0)),
                # "Up" is how the robot left the dock, so the user chooses.
                vol.Optional(
                    CONF_MAP_ROTATION,
                    default=str(options.get(CONF_MAP_ROTATION, DEFAULT_MAP_ROTATION)),
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=["0", "90", "180", "270"],
                        translation_key="map_rotation",
                        mode=selector.SelectSelectorMode.DROPDOWN,
                    )
                ),
                # Why: docs/development/dialogs.md#two-options-are-off-for-a-reason
                vol.Optional(
                    CONF_REGION_SENSORS,
                    default=options.get(
                        CONF_REGION_SENSORS, DEFAULT_REGION_SENSORS
                    ),
                ): bool,
                vol.Optional(
                    CONF_RESEND_SWALLOWED,
                    default=options.get(
                        CONF_RESEND_SWALLOWED, DEFAULT_RESEND_SWALLOWED
                    ),
                ): bool,
                vol.Optional(
                    CONF_PAUSE_TIMEOUT_MIN,
                    default=options.get(
                        CONF_PAUSE_TIMEOUT_MIN, DEFAULT_PAUSE_TIMEOUT_MIN
                    ),
                ): _PAUSE_MINUTES,
                vol.Optional(
                    CONF_MAP_ROOM_LABELS,
                    default=options.get(
                        CONF_MAP_ROOM_LABELS,
                        DEFAULT_MAP_ROOM_LABELS,
                    ),
                ): bool,
                vol.Optional(
                    CONF_FLOOR,
                    default=options.get(CONF_FLOOR, ""),
                ): str,
                vol.Optional(
                    CONF_CORRELATION_ENTITIES,
                    default=options.get(CONF_CORRELATION_ENTITIES, []),
                ): SelectorEntitySelector(
                    SelectorEntitySelectorConfig(
                        domain="sensor",
                        multiple=True,
                    )
                ),
                vol.Optional(
                    CONF_ENABLE_SCHEDULE_CALENDAR,
                    default=options.get(
                        CONF_ENABLE_SCHEDULE_CALENDAR, DEFAULT_ENABLE_SCHEDULE_CALENDAR
                    ),
                ): bool,
            }
        )
        # For a robot with a camera and an account. One that is on can always be switched off.
        if options.get(CONF_OBSTACLE_REVIEW) or (
            self._loaded_data.has_cloud
            and self._robot_has_camera()
        ):
            schema[
                vol.Optional(
                    CONF_OBSTACLE_REVIEW,
                    default=options.get(CONF_OBSTACLE_REVIEW, DEFAULT_OBSTACLE_REVIEW),
                )
            ] = bool
        # The thickness decides which sides of two rooms are one wall.
        if self._loaded_data.map_capability in (
            MapCapability.EPHEMERAL, MapCapability.SMART,
        ):
            layout_fields = _wall_and_door_fields(options)
            ordered: dict[Any, Any] = {}
            for key, value in schema.items():
                ordered[key] = value
                if key == CONF_MAP_ROTATION:
                    ordered.update(layout_fields)
            schema = ordered
        return self._show_settings(schema, section)

    def _robot_has_camera(self) -> bool:
        """Whether iRobot's app reviews pictures for this SKU."""
        roomba = self._loaded_data.roomba
        state = roomba_reported_state(roomba) if roomba is not None else {}
        return offers_obstacle_review(state.get("sku") if isinstance(state, dict) else None)

    def _robot_reports_no_pose(self) -> bool:
        """Whether the robot has sent no position so far. True as well when it is not connected
        yet; the option then does nothing until a mission shows it.
        """
        roomba = self._loaded_data.roomba
        state = roomba_reported_state(roomba) if roomba is not None else {}
        return not reports_local_pose(state if isinstance(state, dict) else {})


    async def async_step_maintenance(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The overview, a table in the text of the menu, and where to change it."""
        tracker = self._loaded_data.maintenance
        words = MaintenanceWording()
        words.hass = self.hass
        words._wording = await async_wording(self.hass)
        levels = await _maintenance_levels(self.hass)

        def _word(key: str, fallback: str) -> str:
            return words._wording.get(key) or fallback

        rows = [
            "| {} | {} | {} | {} |".format(
                _word("overview_item", "Part or task"), _word("overview_level", "Status"),
                _word("overview_left", "Left"), _word("overview_source", "Interval"),
            ),
            "|---|---|---|---|",
        ]
        for item in tracker.items if tracker is not None else []:
            left = (
                f"{item.remaining:g} {_word(f'unit_{item.unit}', item.unit)}"
                if item.remaining is not None and item.unit else "–"
            )
            source = item.interval_source
            rows.append(
                f"| {words._summary(item)} | {levels.get(item.level, item.level)} | {left} "
                f"| {_word(f'source_{source}', source) if source else '–'} |"
            )
        menu = ["maintenance_settings", "maintenance_report"]
        if get_care_guides(self.hass) is not None:
            menu.append("maintenance_guide")
        if self._loaded_data.connection_type != ConnectionType.CLOUD_ONLY:
            menu.append("maintenance_forget")
        return self.async_show_menu(
            step_id="maintenance",
            menu_options=menu,
            description_placeholders={"overview": "\n".join(rows)},
        )

    async def async_step_maintenance_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The list, reminders and pets. A Classic robot also gets the hours per part, where empty
        means automatic; a Prime robot counts them itself.
        """
        from homeassistant.helpers import selector  # noqa: PLC0415

        options = self.config_entry.options
        classic = self._loaded_data.connection_type != ConnectionType.CLOUD_ONLY
        errors: dict[str, str] = {}
        if user_input is not None:
            if (
                user_input.get(CONF_CARE_GUIDE_ON_ERROR) == "list"
                and not user_input.get(CONF_ENABLE_MAINTENANCE_LIST)
            ):
                errors[CONF_CARE_GUIDE_ON_ERROR] = "maintenance_list_needed"
            else:
                updated = dict(options)
                for key in _MAINTENANCE_HOUR_OPTIONS:
                    updated.pop(key, None)
                updated.update({k: v for k, v in user_input.items() if v not in (None, "")})
                hide = bool(updated.get(CONF_HIDE_MAINTENANCE_DIAGNOSTICS, False))
                if hide != bool(options.get(CONF_HIDE_MAINTENANCE_DIAGNOSTICS, False)):
                    async_set_maintenance_diagnostics_hidden(self.hass, self.config_entry, hide)
                return self.async_create_entry(title="", data=updated)

        def _choice(key: str, choices: Any, default: str) -> Any:
            return selector.SelectSelector(selector.SelectSelectorConfig(
                options=list(choices),
                translation_key=key,
                mode=selector.SelectSelectorMode.DROPDOWN,
            )), str(options.get(key, default))

        soon_selector, soon_default = _choice(
            CONF_MAINTENANCE_SOON, MAINTENANCE_SOON_SHARES, DEFAULT_MAINTENANCE_SOON,
        )
        guide_selector, guide_default = _choice(
            CONF_CARE_GUIDE_ON_ERROR, CARE_GUIDE_ON_ERROR_CHOICES, DEFAULT_CARE_GUIDE_ON_ERROR,
        )
        schema: dict[Any, Any] = {
            vol.Optional(
                CONF_ENABLE_MAINTENANCE_LIST,
                default=options.get(CONF_ENABLE_MAINTENANCE_LIST, DEFAULT_ENABLE_MAINTENANCE_LIST),
            ): bool,
            vol.Optional(
                CONF_CARE_REMINDERS,
                default=options.get(CONF_CARE_REMINDERS, DEFAULT_CARE_REMINDERS),
            ): bool,
            vol.Optional(CONF_PETS, default=options.get(CONF_PETS, DEFAULT_PETS)): bool,
            vol.Optional(CONF_MAINTENANCE_SOON, default=soon_default): soon_selector,
            vol.Optional(CONF_CARE_GUIDE_ON_ERROR, default=guide_default): guide_selector,
            vol.Optional(
                CONF_MAINTENANCE_OVERDUE_REPAIRS,
                default=options.get(
                    CONF_MAINTENANCE_OVERDUE_REPAIRS, DEFAULT_MAINTENANCE_OVERDUE_REPAIRS
                ),
            ): bool,
            vol.Optional(
                CONF_MAINTENANCE_CALENDAR,
                default=options.get(CONF_MAINTENANCE_CALENDAR, DEFAULT_MAINTENANCE_CALENDAR),
            ): bool,
            vol.Optional(
                CONF_HIDE_MAINTENANCE_DIAGNOSTICS,
                default=options.get(CONF_HIDE_MAINTENANCE_DIAGNOSTICS, False),
            ): bool,
        }
        if classic:
            hours = selector.NumberSelector(selector.NumberSelectorConfig(
                min=1, max=2000, step=1, mode=selector.NumberSelectorMode.BOX,
                unit_of_measurement="h",
            ))
            for key in _MAINTENANCE_HOUR_OPTIONS:
                schema[vol.Optional(
                    key, description={"suggested_value": options.get(key)},
                )] = hours
        return self.async_show_form(
            step_id="maintenance_settings",
            data_schema=vol.Schema(schema),
            errors=errors,
        )

    async def async_step_maintenance_report(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Report a part replaced or a task done, as maintenance_done does."""
        from homeassistant.helpers import selector  # noqa: PLC0415

        tracker = self._loaded_data.maintenance
        items = [i for i in (tracker.items if tracker is not None else [])]
        errors: dict[str, str] = {}
        placeholders = {"error": ""}
        if user_input is not None and tracker is not None:
            action = user_input.get("action") or None
            try:
                await tracker.async_done(user_input["item"], action, via="settings")
            except HomeAssistantError as err:
                errors["base"] = "maintenance_done_failed"
                placeholders["error"] = str(err)
            else:
                return self.async_create_entry(title="", data=dict(self.config_entry.options))
        return self.async_show_form(
            step_id="maintenance_report",
            data_schema=vol.Schema({
                vol.Required("item"): selector.SelectSelector(selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=i.id, label=f"{i.id} ({i.level})")
                        for i in items
                    ],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                )),
                vol.Optional("action"): selector.SelectSelector(selector.SelectSelectorConfig(
                    options=["replace", "clean"],
                    translation_key="maintenance_action",
                    mode=selector.SelectSelectorMode.LIST,
                )),
            }),
            errors=errors,
            description_placeholders=placeholders,
        )

    def _robot_guides(self) -> list[str]:
        """The care guides for this robot: its entries' first, the most urgent on top."""
        tracker = self._loaded_data.maintenance
        entries = sorted(
            tracker.items if tracker is not None else [],
            key=lambda i: -LEVELS.index(i.level) if i.level in LEVELS else 0,
        )
        found = [i.guide_id for i in entries if i.guide_id]
        braava = context_for(self._loaded_data).series == "braava"
        tasks = ("cliff_sensors", "contact") if braava else (
            "filter", "brushes", "side_brush", "wheel", "cliff_sensors", "contact", "bin",
        )
        found.extend(g for task in tasks if (g := guide_id("clean", task)))
        return [g for n, g in enumerate(found) if g in GUIDES and g not in found[:n]]

    async def async_step_maintenance_guide(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose one of this robot's care guides."""
        from homeassistant.helpers import selector  # noqa: PLC0415

        guides = get_care_guides(self.hass)
        if guides is None:
            return self.async_abort(reason="care_guides_unavailable")
        if user_input is not None:
            self._care_guide = user_input["guide"]
            return await self.async_step_maintenance_guide_show()
        lang = language_for(self.hass.config.language)
        ctx = context_for(self._loaded_data)
        return self.async_show_form(
            step_id="maintenance_guide",
            data_schema=vol.Schema({
                vol.Required("guide"): selector.SelectSelector(selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=g, label=guides.title(g, lang, ctx))
                        for g in self._robot_guides()
                    ],
                    mode=selector.SelectSelectorMode.LIST,
                )),
            }),
        )

    async def async_step_maintenance_guide_show(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The guide, and its entry marked as done from here."""
        guides = get_care_guides(self.hass)
        guide = self._care_guide
        if guides is None or guide not in GUIDES:
            return self.async_abort(reason="care_guides_unavailable")
        tracker = self._loaded_data.maintenance
        items = tracker.items if tracker is not None else []
        entry = guide_entry(items, guide)
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {"error": ""}
        if user_input is not None:
            if user_input.get("done") and entry is not None and tracker is not None:
                try:
                    await tracker.async_done(entry.id, via="settings")
                except HomeAssistantError as err:
                    errors["base"] = "maintenance_done_failed"
                    placeholders["error"] = str(err)
            if not errors:
                return self.async_create_entry(title="", data=dict(self.config_entry.options))
        lang = language_for(self.hass.config.language)
        entry_id = self.config_entry.entry_id
        ctx = context_for(self._loaded_data)
        when = when_text(entry, await async_wording(self.hass))
        page_words = guides.text(lang).get("_page") or {}
        path = guides.page_path(entry_id, guide, lang) or ""
        # HTML with a target: the frontend would open a Markdown link to its own host itself, and end
        # on the overview. In a placeholder, as a translation may hold no tags.
        irobot = irobot_link(items, guide)
        placeholders.update({
            "title": guides.title(guide, lang, ctx),
            "guide": guides.markdown(
                guide, lang, guides.pictures_markdown(entry_id, guide, ctx, lang), ctx, when,
            ),
            "page_link": page_anchor(path, str(page_words.get("open") or "Open as a page")),
            "irobot": (
                f"\n\n[{page_words.get('irobot') or 'iRobot'}]({irobot})" if irobot else ""
            ),
        })
        schema: dict[Any, Any] = {}
        if entry is not None:
            schema[vol.Optional("done", default=False)] = bool
        return self.async_show_form(
            step_id="maintenance_guide_show",
            data_schema=vol.Schema(schema),
            errors=errors,
            description_placeholders=placeholders,
        )

    async def async_step_maintenance_forget(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Forget learned intervals. Nothing ticked means every part."""
        from homeassistant.helpers import selector  # noqa: PLC0415

        tracker = self._loaded_data.maintenance
        if user_input is not None and tracker is not None:
            await tracker.async_forget_learned(user_input.get("item") or ())
            return self.async_create_entry(title="", data=dict(self.config_entry.options))
        parts = [
            i for i in (tracker.items if tracker is not None else [])
            if i.action == "replace" and i.part != "battery" and i.done != "cloud"
        ]
        return self.async_show_form(
            step_id="maintenance_forget",
            data_schema=vol.Schema({
                vol.Optional("item", default=[]): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[
                            selector.SelectOptionDict(
                                value=i.id, label=f"{i.id} ({i.interval_source})",
                            )
                            for i in parts
                        ],
                        multiple=True,
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
            }),
        )

    async def async_step_blocking_sensors(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Which sensors hold back smart_start."""
        from homeassistant.helpers import selector


        if user_input is not None:
            updated = dict(self.config_entry.options)
            updated[CONF_BLOCKING_SENSORS] = user_input.get(CONF_BLOCKING_SENSORS, [])
            updated[CONF_BLOCKING_BEHAVIOR] = user_input.get(CONF_BLOCKING_BEHAVIOR, DEFAULT_BLOCKING_BEHAVIOR)
            updated[CONF_BLOCKING_TIMEOUT_MIN] = int(user_input.get(CONF_BLOCKING_TIMEOUT_MIN, DEFAULT_BLOCKING_TIMEOUT_MIN))
            return self.async_create_entry(title="", data=updated)

        current = self.config_entry.options
        return self.async_show_form(
            step_id="blocking_sensors",
            data_schema=vol.Schema({
                vol.Optional(
                    CONF_BLOCKING_SENSORS,
                    default=current.get(CONF_BLOCKING_SENSORS, []),
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(
                        # Everything that can be on or home: a guest mode is a helper, not a sensor.
                        domain=[
                            "binary_sensor",
                            "input_boolean",
                            "schedule",
                            "person",
                            "device_tracker",
                        ],
                        multiple=True,
                    )
                ),
                vol.Optional(
                    CONF_BLOCKING_BEHAVIOR,
                    default=current.get(CONF_BLOCKING_BEHAVIOR, DEFAULT_BLOCKING_BEHAVIOR),
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=["abort", "queue"],
                        translation_key="blocking_behavior",
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
                vol.Optional(
                    CONF_BLOCKING_TIMEOUT_MIN,
                    default=int(current.get(CONF_BLOCKING_TIMEOUT_MIN, DEFAULT_BLOCKING_TIMEOUT_MIN)),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=5, max=120, step=5,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.SLIDER,
                    )
                ),
            }),
        )


    async def async_step_presence_scheduling(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Schedules that wait until nobody is home."""
        from homeassistant.helpers import selector

        if user_input is not None:
            updated = dict(self.config_entry.options)
            updated[CONF_PRESENCE_SCHEDULING_ENABLED] = user_input.get(
                CONF_PRESENCE_SCHEDULING_ENABLED, False
            )
            updated[CONF_PRESENCE_ENTITIES] = user_input.get(CONF_PRESENCE_ENTITIES, [])
            updated[CONF_PRESENCE_MODE] = user_input.get(
                CONF_PRESENCE_MODE, DEFAULT_PRESENCE_MODE
            )
            updated[CONF_AWAY_DELAY_MIN] = int(
                user_input.get(CONF_AWAY_DELAY_MIN, DEFAULT_AWAY_DELAY_MIN)
            )
            updated[CONF_CLEAN_DELAY_MIN] = int(
                user_input.get(CONF_CLEAN_DELAY_MIN, DEFAULT_CLEAN_DELAY_MIN)
            )
            return self.async_create_entry(title="", data=updated)

        current = self.config_entry.options
        return self.async_show_form(
            step_id="presence_scheduling",
            data_schema=vol.Schema({
                vol.Optional(
                    CONF_PRESENCE_SCHEDULING_ENABLED,
                    default=current.get(CONF_PRESENCE_SCHEDULING_ENABLED, False),
                ): bool,
                vol.Optional(
                    CONF_PRESENCE_ENTITIES,
                    default=current.get(CONF_PRESENCE_ENTITIES, []),
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="person", multiple=True)
                ),
                vol.Optional(
                    CONF_PRESENCE_MODE,
                    default=current.get(CONF_PRESENCE_MODE, DEFAULT_PRESENCE_MODE),
                ): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=["away_only", "always_ask"],
                        translation_key="presence_mode",
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
                vol.Optional(
                    CONF_AWAY_DELAY_MIN,
                    default=int(current.get(CONF_AWAY_DELAY_MIN, DEFAULT_AWAY_DELAY_MIN)),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0, max=60, step=1,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.SLIDER,
                    )
                ),
                vol.Optional(
                    CONF_CLEAN_DELAY_MIN,
                    default=int(current.get(CONF_CLEAN_DELAY_MIN, DEFAULT_CLEAN_DELAY_MIN)),
                ): selector.NumberSelector(
                    selector.NumberSelectorConfig(
                        min=0, max=30, step=1,
                        unit_of_measurement="min",
                        mode=selector.NumberSelectorMode.SLIDER,
                    )
                ),
            }),
        )


    async def async_step_map_management(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The areas and their state. One chosen goes to its form, the blank choice saves all
        changes and closes.
        """
        from homeassistant.helpers import selector


        if not hasattr(self, "_pending_zone_edits"):
            self._pending_zone_edits: dict[str, dict[str, Any]] = {}

        data = self._loaded_data
        options = self.config_entry.options

        if user_input is not None:
            selected = user_input.get("selected_zone", "")
            if not selected:
                return self._save_zone_edits_atomic()
            self._editing_zone_id = selected
            return await self.async_step_map_management_edit()

        zone_options = self._build_zone_index_options(data, options)
        if not zone_options:
            return self.async_create_entry(title="", data=options)

        summary_lines = []
        for opt in zone_options:
            summary_lines.append(opt["label"])
        description_placeholders = {
            "zone_summary": "\n".join(summary_lines[:20]),
            "map": naming_map_markdown(self.hass, self.config_entry) or "",
        }
        # A selector with labels made here takes no translation key, so it is looked up.
        save_label = await self._save_and_close_label()

        return self.async_show_form(
            step_id="map_management",
            data_schema=vol.Schema({
                vol.Optional("selected_zone", default=""): selector.SelectSelector(
                    selector.SelectSelectorConfig(
                        options=[{"value": "", "label": f"─── {save_label} ───"}] + zone_options,
                        mode=selector.SelectSelectorMode.LIST,
                    )
                ),
            }),
            description_placeholders=description_placeholders,
            last_step=False,
        )

    async def _save_and_close_label(self) -> str:
        """`common.save_and_close` in Home Assistant's language, else English. Never raises."""
        from homeassistant.helpers.translation import async_get_translations

        key = f"component.{DOMAIN}.common.save_and_close"
        try:
            table = await async_get_translations(
                self.hass, self.hass.config.language, "common", {DOMAIN}
            )
        except Exception:  # noqa: BLE001
            table = {}
        return table.get(key) or "Save and close"

    async def async_step_map_management_edit(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Rename or hide one area, then back to the list."""
        zone_id = self._editing_zone_id
        data = self._loaded_data
        options = self.config_entry.options
        current_edit = self._pending_zone_edits.get(zone_id, {})

        if user_input is not None:
            # Stored with the others, from the list.
            self._pending_zone_edits[zone_id] = {
                "display_name": user_input.get("display_name", ""),
                "hidden": bool(user_input.get("hidden", False)),
            }
            return await self.async_step_map_management()

        current_name = self._resolve_current_zone_name(zone_id, data, options)
        current_hidden = self._resolve_current_zone_hidden(zone_id, data, options)

        return self.async_show_form(
            step_id="map_management_edit",
            data_schema=vol.Schema({
                vol.Optional(
                    "display_name",
                    default=current_edit.get("display_name", current_name),
                ): str,
                vol.Optional(
                    "hidden",
                    default=current_edit.get("hidden", current_hidden),
                ): bool,
            }),
            description_placeholders={"zone_name": current_name},
            last_step=False,
        )


    def _build_zone_index_options(self, data: RoombaData, options: Mapping[str, Any]) -> list[dict[str, Any]]:
        """The areas for the list, with the changes not saved yet."""

        opts: list[dict[str, Any]] = []

        if data.map_capability == MapCapability.EPHEMERAL and data.room_seg_store:
            for room in data.room_seg_store.rooms.values():
                pending = self._pending_zone_edits.get(str(room.id), {})
                name = pending.get("display_name") or room.name
                hidden = pending.get("hidden", room.hidden)
                tags = []
                if hidden:
                    tags.append("hidden")
                if not room.confirmed:
                    tags.append("unconfirmed")
                if str(room.id) in self._pending_zone_edits:
                    tags.append("*")
                label = name + (f" [{', '.join(tags)}]" if tags else "")
                opts.append({"value": str(room.id), "label": label})

        elif data.map_capability == MapCapability.SMART:
            aliases: dict[str, Any] = options.get(CONF_SMART_ZONE_ALIASES, {})
            hidden_ids: list[Any] = options.get(CONF_SMART_ZONE_HIDDEN, [])
            zone_data: dict[str, Any] = options.get("smart_zone_data", {})
            region_ids: set[str] = set(zone_data.keys())
            cloud = data.cloud_coordinator
            regions = cloud.regions if data.has_cloud and cloud is not None else []
            for r in regions:
                if r.get("id"):
                    region_ids.add(str(r["id"]))
            for rid in sorted(region_ids):
                pending = self._pending_zone_edits.get(rid, {})
                cloud_name = next(
                    (r["name"] for r in regions
                     if str(r.get("id")) == rid and r.get("name")), None
                )
                base_name = (
                    pending.get("display_name")
                    or aliases.get(rid)
                    or cloud_name
                    or zone_data.get(rid, {}).get("name")
                    or f"Zone {rid}"
                )
                hidden = pending.get("hidden", rid in hidden_ids)
                tags = []
                if hidden:
                    tags.append("hidden")
                if rid in aliases:
                    tags.append("aliased")
                if rid in self._pending_zone_edits:
                    tags.append("*")
                label = base_name + (f" [{', '.join(tags)}]" if tags else "")
                opts.append({"value": rid, "label": label})

        return opts

    def _resolve_current_zone_name(self, zone_id: str, data: RoombaData, options: Mapping[str, Any]) -> str:
        """The name shown now."""

        if data.map_capability == MapCapability.EPHEMERAL and data.room_seg_store:
            room = data.room_seg_store.rooms.get(zone_id)
            if room is not None:
                return str(room.name)
            return f"Zone {zone_id}"

        aliases: dict[str, Any] = options.get(CONF_SMART_ZONE_ALIASES, {})
        if zone_id in aliases:
            return str(aliases[zone_id])
        zone_data: dict[str, Any] = options.get("smart_zone_data", {})
        if zone_id in zone_data:
            return zone_data[zone_id].get("name") or f"Zone {zone_id}"
        cloud = data.cloud_coordinator
        if data.has_cloud and cloud is not None:
            for r in cloud.regions:
                if str(r.get("id")) == zone_id:
                    return r.get("name") or f"Zone {zone_id}"
        return f"Zone {zone_id}"

    def _resolve_current_zone_hidden(self, zone_id: str, data: RoombaData, options: Mapping[str, Any]) -> bool:
        """Whether the area is hidden now."""

        if data.map_capability == MapCapability.EPHEMERAL and data.room_seg_store:
            room = data.room_seg_store.rooms.get(zone_id)
            if room is not None:
                return bool(room.hidden)
            return False
        return zone_id in options.get(CONF_SMART_ZONE_HIDDEN, [])

    def _redraw_map_images(self) -> None:
        """Have the map pictures fetched again. The options may not change with a name, so no
        update listener runs.
        """
        async_dispatcher_send(
            self.hass, SIGNAL_MAP_IMAGES_UPDATED.format(self.config_entry.entry_id)
        )

    def _save_zone_edits_atomic(self) -> ConfigFlowResult:
        """Store all changes with one write of the options."""

        data = self._loaded_data
        options = dict(self.config_entry.options)

        if data.map_capability == MapCapability.EPHEMERAL and data.room_seg_store:
            for room_id, edit in self._pending_zone_edits.items():
                if edit.get("hidden"):
                    data.room_seg_store.hide_room(room_id)
                else:
                    data.room_seg_store.unhide_room(room_id)
                    name = edit.get("display_name", "").strip()
                    if name:
                        data.room_seg_store.rename_room(room_id, name)
            self.config_entry.async_create_task(
                self.hass,
                data.room_seg_store.async_save(self.hass, self.config_entry.entry_id),
                name="roomba_plus_room_seg_store_save",
            )
            self._redraw_map_images()
        else:
            aliases: dict[str, Any] = dict(options.get(CONF_SMART_ZONE_ALIASES, {}))
            hidden: list[Any] = list(options.get(CONF_SMART_ZONE_HIDDEN, []))
            zone_data: dict[str, Any] = options.get("smart_zone_data", {})

            for region_id, edit in self._pending_zone_edits.items():
                display_name = edit.get("display_name", "").strip()
                cloud_name: str | None = None
                if data.has_cloud and data.cloud_coordinator is not None:
                    for r in data.cloud_coordinator.regions:
                        if str(r.get("id")) == region_id:
                            cloud_name = r.get("name")
                            break
                if not cloud_name:
                    cloud_name = zone_data.get(region_id, {}).get("name")

                # A name equal to the cloud's would hide a later change in the app.
                if display_name and display_name != cloud_name:
                    aliases[region_id] = display_name
                elif region_id in aliases:
                    del aliases[region_id]

                if edit.get("hidden"):
                    if region_id not in hidden:
                        hidden.append(region_id)
                else:
                    if region_id in hidden:
                        hidden.remove(region_id)

            options[CONF_SMART_ZONE_ALIASES] = aliases
            options[CONF_SMART_ZONE_HIDDEN] = hidden

        self._pending_zone_edits = {}
        return self.async_create_entry(title="", data=options)

    async def async_step_zones(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Name the areas of a robot without a map of its own, one field per area without a name.

        Why: docs/development/dialogs.md#only-what-the-map-on-the-screen-answers
        """

        data = self._loaded_data
        if data.map_capability != MapCapability.EPHEMERAL or not data.room_seg_store:
            return self.async_create_entry(title="", data=self.config_entry.options)

        room_seg_store: RoomSegStore = data.room_seg_store
        unconfirmed = room_seg_store.unconfirmed_rooms

        if user_input is not None:
            for room in unconfirmed:
                name = str(user_input.get(area_field(room.id), "")).strip()
                if name:
                    room_seg_store.rename_room(room.id, name)
            self.config_entry.async_create_task(
                self.hass,
                room_seg_store.async_save(self.hass, self.config_entry.entry_id),
            )
            self._redraw_map_images()
            return self.async_create_entry(title="", data=self.config_entry.options)

        if not unconfirmed:
            return self.async_abort(reason="all_rooms_named")

        picture = naming_map_markdown(self.hass, self.config_entry)
        if picture is None:
            return self.async_abort(reason="naming_needs_map")

        # Labelled with the number in the picture.
        schema = vol.Schema({
            (
                vol.Optional(area_field(r.id), default=r.name)
                if r.name else vol.Optional(area_field(r.id))
            ): str
            for r in unconfirmed
        })
        return self.async_show_form(
            step_id="zones",
            data_schema=schema,
            description_placeholders={
                "map": picture,
                "robot": self.config_entry.title or "this robot",
                "zone_ids": ", ".join(area_number(r.id) for r in unconfirmed),
            },
        )


    async def async_step_smart_zones(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Name the rooms on the map that have no name anywhere.

        Why: docs/development/dialogs.md#only-what-the-map-on-the-screen-answers
        """
        data = self._loaded_data
        state = roomba_reported_state(data.roomba)
        if not capabilities.of_state(state).has_smart_map:
            return self.async_create_entry(title="", data=self.config_entry.options)

        coordinator = data.cloud_coordinator
        if coordinator is None:
            return self.async_abort(reason="naming_needs_account")
        if coordinator.data is None:
            return self.async_abort(reason="account_rooms_not_loaded")

        options = self.config_entry.options
        unnamed = smart_rooms_to_name(data, options)
        if not unnamed:
            return self.async_abort(reason="all_rooms_named")

        if user_input is not None:
            new_labels = dict(options.get("smart_zone_labels") or {})
            new_zone_data: dict[str, Any] = dict(options.get("smart_zone_data") or {})
            # The rooms asked for are on the map the form showed.
            shown = data.umf_aligner.pmap_id if data.umf_aligner is not None else None
            pmap_id = (
                shown if isinstance(shown, str) and shown
                else str(coordinator.active_pmap_id or "")
            )
            for rid in unnamed:
                label = str(user_input.get(f"Room {rid}", "")).strip()
                if label:
                    new_labels[rid] = label
                    new_zone_data[rid] = {"name": label, "pmap_id": pmap_id}
            new_options = dict(options)
            # `smart_zone_data` is what clean_room reads.
            new_options["smart_zone_labels"] = new_labels
            new_options["smart_zone_data"] = new_zone_data
            return self.async_create_entry(title="", data=new_options)

        picture = naming_map_markdown(self.hass, self.config_entry)
        if picture is None:
            return self.async_abort(reason="naming_needs_map")

        schema = vol.Schema({vol.Optional(f"Room {rid}"): str for rid in unnamed})
        return self.async_show_form(
            step_id="smart_zones",
            data_schema=schema,
            description_placeholders={
                "map": picture,
                "robot": self.config_entry.title or "this robot",
                "zone_ids": ", ".join(unnamed),
            },
        )

    async def async_step_smart_zones_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Rooms by number, for a Smart Map robot without an account.

        First the numbers ("region_ids"), then a name for each ("zone_names"). The map comes from
        the robot's state.
        """

        state = roomba_reported_state(self._loaded_data.roomba)
        if not capabilities.of_state(state).has_smart_map:
            return self.async_create_entry(title="", data=self.config_entry.options)

        errors: dict[str, str] = {}
        existing_labels: dict[str, Any] = self.config_entry.options.get("smart_zone_labels", {})
        existing_zone_data: dict[str, Any] = self.config_entry.options.get("smart_zone_data", {})


        if user_input is not None and "region_ids" in user_input:
            raw = user_input["region_ids"]
            pending = [r.strip() for r in raw.replace(",", " ").split() if r.strip()]
            if not pending:
                errors["region_ids"] = "no_valid_ids"
            else:
                self._pending_zone_ids = pending
                default_text = "\n".join(
                    f"{rid}={existing_labels.get(rid, '')}" for rid in pending
                )
                return self.async_show_form(
                    step_id="smart_zones_manual",
                    data_schema=vol.Schema(
                        {vol.Required("zone_names", default=default_text): str}
                    ),
                    description_placeholders={
                        "zone_ids": ", ".join(pending),
                        "zone_count": str(len(pending)),
                    },
                    last_step=True,
                )

        elif user_input is not None and "zone_names" in user_input:
            # One "id=Name" per line; any other line is skipped.
            raw = user_input["zone_names"].strip()
            parsed: dict[str, str] = {}
            for line in raw.splitlines():
                line = line.strip()
                if not line or "=" not in line:
                    continue
                rid_part, _, name_part = line.partition("=")
                rid = rid_part.strip()
                name = name_part.strip()
                if rid and name:
                    parsed[rid] = name

            current_pmap_id = ""
            last = state.get("lastCommand", {})
            if last.get("pmap_id"):
                current_pmap_id = last["pmap_id"]
            else:
                for entry in state.get("cleanSchedule2", []):
                    if entry.get("cmd", {}).get("pmap_id"):
                        current_pmap_id = entry["cmd"]["pmap_id"]
                        break
            if not current_pmap_id:
                pmaps: list[dict[str, Any]] = state.get("pmaps", [])
                if pmaps:
                    current_pmap_id = next(iter(pmaps[0]), "")

            # Both errors show the form again. Nothing is saved then.
            if not parsed or not current_pmap_id:
                errors["zone_names"] = (
                    "no_valid_ids" if not parsed else "pmap_not_resolved"
                )
                pending = self._pending_zone_ids
                default_text = "\n".join(f"{rid}=" for rid in pending)
                return self.async_show_form(
                    step_id="smart_zones_manual",
                    data_schema=vol.Schema(
                        {vol.Required("zone_names", default=default_text): str}
                    ),
                    description_placeholders={
                        "zone_ids": ", ".join(pending),
                        "zone_count": str(len(pending)),
                    },
                    errors=errors,
                    last_step=True,
                )

            new_labels = dict(existing_labels)
            new_zone_data = dict(existing_zone_data)
            new_discovered = list(self.config_entry.options.get("discovered_zone_ids", []))

            for rid, name in parsed.items():
                new_labels[rid] = name
                new_zone_data[rid] = {"name": name, "pmap_id": current_pmap_id}
                if rid not in new_discovered:
                    new_discovered.append(rid)

            new_options = dict(self.config_entry.options)
            new_options["smart_zone_labels"] = new_labels
            new_options["smart_zone_data"] = new_zone_data
            new_options["discovered_zone_ids"] = sorted(new_discovered)
            return self.async_create_entry(title="", data=new_options)

        return self.async_show_form(
            step_id="smart_zones_manual",
            data_schema=vol.Schema({
                vol.Required("region_ids"): str,
            }),
            description_placeholders={},
            errors=errors,
            last_step=False,
        )

    async def async_step_cloud_credentials(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the account. Two empty fields take it away and switch the cloud off.

        The login is tried in async_step_test_cloud_connection before anything is saved.
        """
        errors: dict[str, str] = self._cloud_cred_errors
        self._cloud_cred_errors = {}
        current_user = self.config_entry.data.get(CONF_IROBOT_USERNAME, "")

        if user_input is not None:
            self._pending_cloud_creds = {
                "username": user_input.get(CONF_IROBOT_USERNAME, "").strip(),
                "password": user_input.get(CONF_IROBOT_PASSWORD, "").strip(),
            }
            return await self.async_step_test_cloud_connection()

        return self.async_show_form(
            step_id="cloud_credentials",
            data_schema=vol.Schema({
                vol.Optional(CONF_IROBOT_USERNAME, default=current_user): str,
                vol.Optional(CONF_IROBOT_PASSWORD, default=""): str,
            }),
            errors=errors,
            description_placeholders={
                # No word: this stands inside a translated sentence.
                "current_user": current_user or "–",
            },
        )

    async def async_step_test_cloud_connection(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Try the login, then save and reload; or back to the form with the reason."""
        pending = self._pending_cloud_creds
        username = pending.get("username", "")
        password = pending.get("password", "")

        new_data = dict(self.config_entry.data)

        if username and password:
            account, error = await _async_check_cloud_login(
                self.hass, username, password
            )
            if account is None:
                self._cloud_cred_errors = {"base": error or "cloud_unknown"}
                return await self.async_step_cloud_credentials()
            async_offer(self.hass, account, username, password)
            _async_update_account_siblings(
                self.hass, self.config_entry, username, password
            )
            new_data[CONF_IROBOT_USERNAME] = username
            new_data[CONF_IROBOT_PASSWORD] = password
        else:
            new_data.pop(CONF_IROBOT_USERNAME, None)
            new_data.pop(CONF_IROBOT_PASSWORD, None)

        self.hass.config_entries.async_update_entry(
            self.config_entry, data=new_data
        )
        await self.hass.config_entries.async_reload(self.config_entry.entry_id)
        return self.async_create_entry(title="", data=self.config_entry.options)


    async def async_step_room_schedule(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """How often each room is to be cleaned; "learned" is the default.

        Only with an account: no other room ids are stable. A room gone from the map is dropped.
        """
        data = self._loaded_data
        if (
            not hasattr(data, "map_capability")
            or data.map_capability.value != "smart"
            or not data.has_cloud
            or data.cloud_coordinator is None
        ):
            return self.async_abort(reason="room_schedule_not_supported")

        room_names = sorted(
            r["name"]
            for r in (data.cloud_coordinator.regions or [])
            if r.get("name")
        )
        if not room_names:
            return self.async_abort(reason="room_schedule_no_rooms")

        if user_input is not None:
            updated = dict(self.config_entry.options)
            schedule = {
                room: freq
                for room, freq in user_input.items()
                if room in room_names                      # orphan filter
                and freq in ROOM_SCHEDULE_INTERVALS        # "learned" drops out
            }
            updated[CONF_ROOM_SCHEDULE] = schedule
            return self.async_create_entry(title="", data=updated)

        current = self.config_entry.options.get(CONF_ROOM_SCHEDULE) or {}
        freq_options = [ROOM_SCHEDULE_LEARNED, *ROOM_SCHEDULE_INTERVALS]
        schema = vol.Schema({
            vol.Optional(
                room,
                default=current.get(room, ROOM_SCHEDULE_LEARNED),
            ): SelectSelector(
                SelectSelectorConfig(
                    options=freq_options,
                    translation_key="room_schedule_frequency",
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
            for room in room_names
        })
        return self.async_show_form(step_id="room_schedule", data_schema=schema)

    async def async_step_demand_cleaning(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Cleaning by dirt. A robot it does not work on gets the reason."""
        data = self._loaded_data
        if data.prime_robot is not None:
            return await self.async_step_demand_cleaning_prime(user_input)
        if (
            not hasattr(data, "map_capability")
            or data.map_capability.value != "smart"
            or not data.has_cloud
        ):
            return self.async_abort(reason="demand_cleaning_not_supported")
        if user_input is not None:
            updated = dict(self.config_entry.options)
            updated[CONF_DEMAND_CLEANING_ENABLED] = user_input.get(
                CONF_DEMAND_CLEANING_ENABLED, False
            )
            updated[CONF_DEMAND_MULTIPLIER] = float(user_input.get(
                CONF_DEMAND_MULTIPLIER, TRIGGER_MULTIPLIER_DEFAULT
            ))
            return self.async_create_entry(title="", data=updated)

        options = self.config_entry.options
        return self.async_show_form(
            step_id="demand_cleaning",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_DEMAND_CLEANING_ENABLED,
                        default=options.get(CONF_DEMAND_CLEANING_ENABLED, False),
                    ): bool,
                    vol.Optional(
                        CONF_DEMAND_MULTIPLIER,
                        default=float(options.get(
                            CONF_DEMAND_MULTIPLIER, TRIGGER_MULTIPLIER_DEFAULT
                        )),
                    ): vol.All(
                        vol.Coerce(float),
                        vol.Range(min=1.1, max=5.0),
                    ),
                }
            ),
        )

    async def async_step_demand_cleaning_prime(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The same on a Prime robot: a switch only, since it brings its own threshold."""
        if user_input is not None:
            updated = dict(self.config_entry.options)
            updated[CONF_DEMAND_CLEANING_ENABLED] = bool(
                user_input.get(CONF_DEMAND_CLEANING_ENABLED, False)
            )
            return self.async_create_entry(title="", data=updated)
        return self.async_show_form(
            step_id="demand_cleaning_prime",
            data_schema=vol.Schema({
                vol.Optional(
                    CONF_DEMAND_CLEANING_ENABLED,
                    default=bool(self.config_entry.options.get(
                        CONF_DEMAND_CLEANING_ENABLED, False
                    )),
                ): bool,
            }),
        )


@callback
def _async_get_roomba_discovery() -> RoombaDiscovery:
    """The search on the network."""
    return RoombaDiscovery()


@callback
def _async_blid_from_hostname(hostname: str) -> str:
    """The robot's id from a name such as 'roomba-XXYYZZ'."""
    return hostname.split("-")[1].split(".", maxsplit=1)[0].upper()


async def _async_discover_roombas(
    hass: HomeAssistant, host: str | None = None
) -> list[RoombaInfo]:
    """The robots that answer, on one address or on the whole network.

    One search at a time, by a lock.
    """
    discovered_hosts: set[str] = set()
    devices: list[RoombaInfo] = []
    discover_lock: asyncio.Lock = hass.data.setdefault(
        ROOMBA_DISCOVERY_LOCK, asyncio.Lock()
    )
    discover_attempts = HOST_ATTEMPTS if host else ALL_ATTEMPTS

    for attempt in range(discover_attempts + 1):
        async with discover_lock:
            discovery = _async_get_roomba_discovery()
            discovered: set[RoombaInfo] = set()
            try:
                if host:
                    device = await discovery.get(host)
                    if device:
                        discovered.add(device)
                else:
                    discovered = await discovery.get_all()
            except OSError:
                await asyncio.sleep(ROOMBA_WAKE_TIME * attempt)
                continue
            else:
                for device in discovered:
                    if device.ip not in discovered_hosts:
                        discovered_hosts.add(device.ip)
                        devices.append(device)
            finally:
                # Else the port stays taken, and the next attempt fails.
                await discovery.aclose()

        if host and host in discovered_hosts:
            return devices

        await asyncio.sleep(ROOMBA_WAKE_TIME)

    return devices
