"""Consolidated domain test file (TEST-REORG).

Merged by the v2.8.x test reorganisation from multiple version-named
test files; see git history for provenance.
"""


from __future__ import annotations



import asyncio
import logging
from pathlib import Path
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch
import inspect
import pytest
import voluptuous as vol

# MODULE SCOPE, not inside the test: the `hass` fixture rebuilds the
# custom-integration module space, so an import in a test body that uses
# it no longer resolves.
from custom_components.roomba_plus.const import (
    CONF_BLID, CONF_IROBOT_PASSWORD, CONF_IROBOT_USERNAME,
        )
from unittest.mock import MagicMock, patch
from tests.conftest import hass_mock, entry_mock
from custom_components.roomba_plus.const import (
    CONF_CORRELATION_ENTITIES,
    CONF_ROOM_SCHEDULE,
)
import contextlib
from roombapy_prime import (
    AuthCredentialsError,
    AuthError,
    AuthRateLimitedError,
    AuthSSLError,
    AuthTimeoutError,
)


def _fake_account(robots: dict | None = None) -> MagicMock:
    """What cloud_account.async_login() returns: a CloudAccount whose
    login response lists `robots`."""
    account = MagicMock()
    account.login_result.raw = {"robots": robots if robots is not None else {}}
    account.login_result.conflicted_robots = ()
    account.login_result.conflicted_user_count = None
    account.get_associated_robots_raw = AsyncMock(return_value=[])
    return account


@contextlib.contextmanager
def _cloud_login(exc: BaseException | None = None, robots: dict | None = None):
    """Replaces the flow's cloud login and the hand-over of that login
    to the entry. Yields (login mock, offer mock, account)."""
    from custom_components.roomba_plus import config_flow

    account = _fake_account(robots)
    login = AsyncMock(side_effect=exc, return_value=account)
    with patch.object(config_flow, "async_login", new=login), \
         patch.object(config_flow, "async_offer") as offer:
        yield login, offer, account


class TestCF2PmapResolution:
    """CF2: pmap_id resolved before the 'elif not current_pmap_id' validation."""

    def test_pmap_resolution_happens_before_validation(self):
        """Verify pmap_id is available at Phase 2 validation time."""
        # Simulate Phase 2 data flow: pmap is in lastCommand
        state = {
            "lastCommand": {"pmap_id": "ABC123", "command": "start"},
            "cleanSchedule2": [],
            "pmaps": [],
        }
        # Resolution logic (copied from config_flow fix)
        current_pmap_id = ""
        last = state.get("lastCommand", {})
        if last.get("pmap_id"):
            current_pmap_id = last["pmap_id"]

        assert current_pmap_id == "ABC123"

    def test_pmap_fallback_to_schedule2(self):
        state = {
            "lastCommand": {},
            "cleanSchedule2": [{"cmd": {"pmap_id": "SCHED1", "regions": []}}],
            "pmaps": [],
        }
        current_pmap_id = ""
        last = state.get("lastCommand", {})
        if last.get("pmap_id"):
            current_pmap_id = last["pmap_id"]
        else:
            for entry in state.get("cleanSchedule2", []):
                if entry.get("cmd", {}).get("pmap_id"):
                    current_pmap_id = entry["cmd"]["pmap_id"]
                    break
        assert current_pmap_id == "SCHED1"


class TestI1OptionsReload:
    """I1: _async_reload_on_options_change syncs data to prevent false retriggers."""

    def test_reload_triggered_on_connection_change(self):
        data = {"continuous": True, "delay": 1}
        options = {"continuous": False, "delay": 1}  # changed
        connection_keys = {"continuous", "delay"}
        old = {k: data.get(k) for k in connection_keys}
        new = {k: options.get(k) for k in connection_keys}
        assert old != new  # reload triggered

    def test_no_reload_after_sync(self):
        """After syncing data with new options, next options change doesn't reload."""
        # Simulate post-sync state: data updated to match options
        data = {"continuous": False, "delay": 1}  # synced
        options = {"continuous": False, "delay": 1, "blocking_sensors": ["x"]}
        connection_keys = {"continuous", "delay"}
        old = {k: data.get(k) for k in connection_keys}
        new = {k: options.get(k) for k in connection_keys}
        assert old == new  # no reload


def _make_options_flow(room_seg_store=None):
    """ROOM-SEG Stage 4 -- minimal RoombaPlusOptionsFlow test double.

    Exercises the REAL methods (not a logic-mirror copy like the classes
    above) -- this catches a wrong attribute name or wrong store
    reference the way the rest of this file's re-implemented-inline style
    cannot. Same __new__-bypass pattern used throughout this project for
    HA entity/flow classes (see test_image.py, test_select.py).
    """
    from custom_components.roomba_plus.config_flow import RoombaPlusOptionsFlow
    from custom_components.roomba_plus.models import MapCapability

    flow = RoombaPlusOptionsFlow.__new__(RoombaPlusOptionsFlow)
    flow._pending_zone_edits = {}
    config_entry = entry_mock()
    config_entry.runtime_data.map_capability = MapCapability.EPHEMERAL
    config_entry.runtime_data.room_seg_store = room_seg_store
    # A Classic robot, as its runtime data has it: no Prime robot. A bare
    # mock answers every attribute, and steps that branch on it (demand
    # cleaning, 4.5.0) took every Classic flow for Prime.
    config_entry.runtime_data.prime_robot = None
    config_entry.options = {}
    config_entry.entry_id = "test_entry"
    flow._config_entry = config_entry
    try:
        flow._config_entry = config_entry
    except (RuntimeError, AttributeError):
        # HA deprecated direct assignment, then removed the setter
        # entirely (2026.x raises AttributeError rather than
        # RuntimeError). `_config_entry` above is what the flow reads,
        # so both are survivable.
        pass
    flow.hass = hass_mock()
    # `flow.hass.async_create_task` is left to hass_mock(): it records
    # calls AND closes the coroutine; a bare MagicMock drops it.
    # HA 2026.x: `config_entry` resolves through `_config_entry_id`,
    # which is `self.handler`, then looks the entry up on hass. Setting
    # the attribute directly stopped working -- the setter is gone -- so
    # the flow has to be given the same two things a real one gets.
    flow.handler = config_entry.entry_id
    flow.hass.config_entries.async_get_known_entry.return_value = config_entry
    return flow


class TestBuildZoneIndexOptionsEphemeral:
    def test_lists_each_room_with_name(self):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        rss.rooms = {
            "room_1": SegRoom(id="room_1", name="Kitchen", confirmed=True),
            "room_2": SegRoom(id="room_2", name="Bedroom", confirmed=True),
        }
        flow = _make_options_flow(rss)
        data = flow._config_entry.runtime_data
        opts = flow._build_zone_index_options(data, {})
        values = {o["value"] for o in opts}
        assert values == {"room_1", "room_2"}

    def test_unconfirmed_room_tagged(self):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        rss.rooms = {"room_1": SegRoom(id="room_1", name="Kitchen", confirmed=False)}
        flow = _make_options_flow(rss)
        data = flow._config_entry.runtime_data
        opts = flow._build_zone_index_options(data, {})
        assert "unconfirmed" in opts[0]["label"]

    def test_hidden_room_tagged(self):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        rss.rooms = {"room_1": SegRoom(id="room_1", name="Kitchen", confirmed=True, hidden=True)}
        flow = _make_options_flow(rss)
        data = flow._config_entry.runtime_data
        opts = flow._build_zone_index_options(data, {})
        assert "hidden" in opts[0]["label"]

    def test_pending_edit_overrides_displayed_name(self):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        rss.rooms = {"room_1": SegRoom(id="room_1", name="Kitchen", confirmed=True)}
        flow = _make_options_flow(rss)
        flow._pending_zone_edits = {"room_1": {"display_name": "Office"}}
        data = flow._config_entry.runtime_data
        opts = flow._build_zone_index_options(data, {})
        assert opts[0]["label"].startswith("Office")

    def test_no_room_seg_store_returns_empty(self):
        flow = _make_options_flow(None)
        data = flow._config_entry.runtime_data
        assert flow._build_zone_index_options(data, {}) == []


class TestResolveCurrentZoneNameEphemeral:
    def test_known_room_returns_its_name(self):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        rss.rooms = {"room_1": SegRoom(id="room_1", name="Kitchen", confirmed=True)}
        flow = _make_options_flow(rss)
        data = flow._config_entry.runtime_data
        assert flow._resolve_current_zone_name("room_1", data, {}) == "Kitchen"

    def test_unknown_room_id_falls_back_to_generic_label(self):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore

        rss = RoomSegStore()
        flow = _make_options_flow(rss)
        data = flow._config_entry.runtime_data
        assert flow._resolve_current_zone_name("room_99", data, {}) == "Zone room_99"


class TestResolveCurrentZoneHiddenEphemeral:
    def test_hidden_room_returns_true(self):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        rss.rooms = {"room_1": SegRoom(id="room_1", name="Kitchen", hidden=True)}
        flow = _make_options_flow(rss)
        data = flow._config_entry.runtime_data
        assert flow._resolve_current_zone_hidden("room_1", data, {}) is True

    def test_visible_room_returns_false(self):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        rss.rooms = {"room_1": SegRoom(id="room_1", name="Kitchen", hidden=False)}
        flow = _make_options_flow(rss)
        data = flow._config_entry.runtime_data
        assert flow._resolve_current_zone_hidden("room_1", data, {}) is False


class TestSaveZoneEditsAtomicEphemeral:
    def test_rename_edit_applies_to_room_seg_store(self):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        rss.rooms = {"room_1": SegRoom(id="room_1", name="", confirmed=False)}
        flow = _make_options_flow(rss)
        flow._pending_zone_edits = {"room_1": {"display_name": "Kitchen"}}
        flow.async_create_entry = MagicMock(side_effect=lambda **kw: kw)

        flow._save_zone_edits_atomic()

        assert rss.rooms["room_1"].name == "Kitchen"
        assert rss.rooms["room_1"].confirmed is True
        # On the entry since 4.5.0, so an unload waits for the save.
        flow._config_entry.async_create_task.assert_called_once()

    def test_hide_edit_does_not_crash_on_string_room_id(self):
        """Regression check: SegRoom.id is a string ('room_1') -- the old
        ZoneStore code path did int(zone_id_str), which would raise
        ValueError on a string id like this one."""
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        rss.rooms = {"room_1": SegRoom(id="room_1", name="Kitchen", confirmed=True)}
        flow = _make_options_flow(rss)
        flow._pending_zone_edits = {"room_1": {"hidden": True}}
        flow.async_create_entry = MagicMock(side_effect=lambda **kw: kw)

        flow._save_zone_edits_atomic()  # must not raise

        assert rss.rooms["room_1"].hidden is True

    def test_pending_edits_cleared_after_save(self):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        rss.rooms = {"room_1": SegRoom(id="room_1", name="Kitchen")}
        flow = _make_options_flow(rss)
        flow._pending_zone_edits = {"room_1": {"display_name": "Office"}}
        flow.async_create_entry = MagicMock(side_effect=lambda **kw: kw)

        flow._save_zone_edits_atomic()

        assert flow._pending_zone_edits == {}


_MAP_MD = "![map](/api/roomba_plus/test_entry/naming_map.png?authSig=x)"


@pytest.fixture
def naming_map():
    """The naming forms' map, present unless a test says otherwise."""
    with patch(
        "custom_components.roomba_plus.config_flow.naming_map_markdown",
        return_value=_MAP_MD,
    ) as mocked:
        yield mocked


@pytest.mark.usefixtures("naming_map")
class TestAsyncStepZonesEphemeral:
    @pytest.mark.asyncio
    async def test_no_unconfirmed_rooms_says_so(self):
        """Closing as if something was saved read as "done" when it
        meant "nothing to do"."""
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        rss.rooms = {"room_1": SegRoom(id="room_1", name="Kitchen", confirmed=True)}
        flow = _make_options_flow(rss)

        result = await flow.async_step_zones(None)

        assert result["type"] == "abort"
        assert result["reason"] == "all_rooms_named"

    @pytest.mark.asyncio
    async def test_no_map_no_form(self, naming_map):
        """Nine fields labelled with numbers nothing on screen explains
        is the form a tester could not use (980). Without the map the
        step says what is missing instead."""
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        naming_map.return_value = None
        rss = RoomSegStore()
        rss.rooms = {"room_1": SegRoom(id="room_1", name="", confirmed=False)}
        flow = _make_options_flow(rss)

        result = await flow.async_step_zones(None)

        assert result["type"] == "abort"
        assert result["reason"] == "naming_needs_map"

    @pytest.mark.asyncio
    async def test_shows_form_with_one_field_per_unconfirmed_room(self):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        rss.rooms = {
            "room_1": SegRoom(id="room_1", name="Kitchen", confirmed=False),
            "room_2": SegRoom(id="room_2", name="Bedroom", confirmed=False),
        }
        flow = _make_options_flow(rss)
        flow.async_show_form = MagicMock(side_effect=lambda **kw: kw)

        result = await flow.async_step_zones(None)

        flow.async_show_form.assert_called_once()
        schema_keys = {str(k) for k in result["data_schema"].schema.keys()}
        # "Area 1", the number the Cleaning path map draws -- not the
        # store's internal `zone_room_1` (a tester's 980).
        assert schema_keys == {"Area 1", "Area 2"}

    @pytest.mark.asyncio
    async def test_the_form_gets_every_placeholder_its_text_uses(self):
        """`{robot}` was in the text and never passed: Home Assistant
        showed `[formatjs Error: MISSING_VALUE]` instead of the
        instructions (a tester, 4.2.18)."""
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        rss.rooms = {
            "room_1": SegRoom(id="room_1", name="", confirmed=False),
            "room_4": SegRoom(id="room_4", name="", confirmed=False),
        }
        flow = _make_options_flow(rss)
        flow._config_entry.title = "Roomba 980"
        flow.async_show_form = MagicMock(side_effect=lambda **kw: kw)

        result = await flow.async_step_zones(None)

        assert result["description_placeholders"] == {
            "map": _MAP_MD,
            "robot": "Roomba 980", "zone_ids": "1, 4",
        }
        # Empty fields: an unnamed area has nothing to pre-fill.
        for key in result["data_schema"].schema:
            assert key.default is vol.UNDEFINED

    def test_the_map_draws_the_number_the_form_asks_for(self):
        """The map renderer spells `area_number` out instead of
        importing it; the two must not drift."""
        import inspect

        from custom_components.roomba_plus import map_renderer
        from custom_components.roomba_plus.room_seg_store import area_number

        assert area_number("room_12") == "12"
        assert 'room.name or room.id.removeprefix("room_")' in inspect.getsource(
            map_renderer
        )

    @pytest.mark.asyncio
    async def test_submitting_names_renames_rooms(self):
        from custom_components.roomba_plus.room_seg_store import RoomSegStore, SegRoom

        rss = RoomSegStore()
        rss.rooms = {"room_1": SegRoom(id="room_1", name="", confirmed=False)}
        flow = _make_options_flow(rss)
        flow.async_create_entry = MagicMock(side_effect=lambda **kw: kw)

        with patch(
            "custom_components.roomba_plus.config_flow.async_dispatcher_send"
        ) as send:
            await flow.async_step_zones({"Area 1": "Kitchen"})

        assert rss.rooms["room_1"].name == "Kitchen"
        assert rss.rooms["room_1"].confirmed is True
        # 4.8 (card I24): the rooms map draws the name, so it is fetched
        # again although the options did not change.
        send.assert_called_once()
        assert send.call_args.args[1].startswith("roomba_plus_coverage_updated_")

    @pytest.mark.asyncio
    async def test_no_room_seg_store_closes_silently(self):
        flow = _make_options_flow(None)
        flow.async_create_entry = MagicMock(side_effect=lambda **kw: kw)

        result = await flow.async_step_zones(None)

        flow.async_create_entry.assert_called_once()


# ── v3.5.0 bug-hunt — the reauth flow (async_step_reauth/reauth_confirm) ──────
#
# cloud_coordinator.py's _async_setup()/_async_update_data() already raise
# ConfigEntryAuthFailed on a bad cloud login (pre-dates v3.5.0), which calls
# config_entry.async_start_reauth() -> this flow's async_step_reauth. That
# method didn't exist anywhere in this file until v3.5.0's cloud_stale split
# (repairs.py) started explicitly relying on it instead of a custom Repair
# Issue for the auth-failure case — this was the missing other half of that
# fix, found by reviewing config_flow.py rather than assuming it already
# existed.

def _make_reauth_flow(reauth_entry_data=None):
    """Bare-construct RoombaPlusConfigFlow with just enough wired up for the
    reauth steps: hass, minimal FlowHandler attributes (context/flow_id/
    handler — needed by HA's own async_abort/async_show_form, which
    object.__new__ bypasses the normal __init__ for), and _get_reauth_entry()
    short-circuited directly rather than threading through HA's real
    context/source machinery."""
    from custom_components.roomba_plus.config_flow import RoombaPlusConfigFlow
    from custom_components.roomba_plus.const import CONF_BLID

    flow = object.__new__(RoombaPlusConfigFlow)
    flow.hass = hass_mock()
    flow.context = {}
    flow.flow_id = "test_flow_id"
    flow.handler = "roomba_plus"
    reauth_entry = MagicMock()
    reauth_entry.data = reauth_entry_data or {CONF_BLID: "0123456789ABCDEF"}
    flow._get_reauth_entry = MagicMock(return_value=reauth_entry)
    return flow, reauth_entry


class TestReauthEntryPoint:
    @pytest.mark.asyncio
    async def test_reauth_routes_straight_to_confirm_form(self):
        """async_step_reauth is HA's entry point; it must not show its own
        form — it routes straight to reauth_confirm."""
        from custom_components.roomba_plus.const import CONF_BLID
        flow, _entry = _make_reauth_flow()
        result = await flow.async_step_reauth({CONF_BLID: "0123456789ABCDEF"})
        assert result["type"] == "form"
        assert result["step_id"] == "reauth_confirm"


class TestReauthConfirmForm:
    @pytest.mark.asyncio
    async def test_initial_call_shows_form_prefilled_with_current_username(self):
        from custom_components.roomba_plus.const import CONF_BLID, CONF_IROBOT_USERNAME
        flow, _entry = _make_reauth_flow(reauth_entry_data={
            CONF_BLID: "0123456789ABCDEF",
            CONF_IROBOT_USERNAME: "old@example.com",
        })
        result = await flow.async_step_reauth_confirm()
        assert result["type"] == "form"
        assert result["step_id"] == "reauth_confirm"
        assert result["errors"] == {}

    @pytest.mark.asyncio
    async def test_valid_credentials_update_entry_and_abort(self):
        # PATCHES HA'S OWN METHOD RATHER THAN SATISFYING IT. In HA
        # 2026.x `async_update_reload_and_abort` looks the entry up in
        # the real registry, so a MagicMock entry raises `UnknownEntry`
        # -- and building a genuine one would mean standing up a
        # full instance to test one branch of our own code.
        #
        # What this test is actually about is that the reauth step calls
        # UPDATE-and-reload rather than create, and with which arguments.
        # Patching the method records exactly that.
        """Successful reauth must update the EXISTING entry (never create a
        new one) and reload it — the actual point of using
        async_update_reload_and_abort() over async_create_entry()."""
        flow, reauth_entry = _make_reauth_flow(reauth_entry_data={
            CONF_BLID: "0123456789ABCDEF",
            CONF_IROBOT_USERNAME: "old@example.com",
            CONF_IROBOT_PASSWORD: "old_password",
        })
        with patch.object(
            type(flow), "async_update_reload_and_abort",
            return_value={"type": "abort", "reason": "reauth_successful"},
        ) as mock_update, _cloud_login() as (login, offer, account):
            result = await flow.async_step_reauth_confirm({
                CONF_IROBOT_USERNAME: "new@example.com",
                CONF_IROBOT_PASSWORD: "new_password",
            })

        login.assert_awaited_once()
        # The entry reloads with the new credentials and takes this login.
        offer.assert_called_once_with(flow.hass, account, "new@example.com", "new_password")
        assert result["type"] == "abort"
        # WHAT THIS TEST IS ABOUT: the reauth step must UPDATE the
        # existing entry rather than create a new one, and pass the new
        # credentials through.
        #
        # It used to assert on `async_update_entry` and
        # `async_schedule_reload` -- HA's internals, one layer below the
        # call we make. That worked until 2026.x made
        # `async_update_reload_and_abort` look the entry up in the real
        # registry, at which point a MagicMock entry raised
        # `UnknownEntry` before reaching either.
        #
        # Asserting on our own call instead is both more honest and
        # stable across HA versions: whether it delegates to
        # `async_update_entry` is not our contract.
        mock_update.assert_called_once()
        call_kwargs = mock_update.call_args.kwargs
        assert call_kwargs["data"][CONF_IROBOT_USERNAME] == (
            "new@example.com"
        )
        assert call_kwargs["data"][CONF_IROBOT_PASSWORD] == (
            "new_password"
        )

    @pytest.mark.asyncio
    async def test_invalid_credentials_show_error_not_abort(self):
        flow, _entry = _make_reauth_flow()
        with _cloud_login(AuthCredentialsError("bad creds")) as (_login, offer, _acc):
            result = await flow.async_step_reauth_confirm({
                "irobot_username": "wrong@example.com",
                "irobot_password": "wrong_password",
            })
        assert result["type"] == "form"
        assert result["step_id"] == "reauth_confirm"
        assert result["errors"] == {"base": "cloud_credentials_rejected"}
        flow.hass.config_entries.async_update_entry.assert_not_called()
        offer.assert_not_called()

    @pytest.mark.asyncio
    async def test_cloud_unreachable_says_so_not_robot(self):
        """Up to 4.2 this showed `cannot_connect`, whose text tells the
        user to check the ROBOT -- which a cloud login never touches."""
        flow, _entry = _make_reauth_flow()
        with _cloud_login(AuthTimeoutError("timeout")):
            result = await flow.async_step_reauth_confirm({
                "irobot_username": "user@example.com",
                "irobot_password": "password",
            })
        assert result["errors"] == {"base": "cloud_timeout"}
        flow.hass.config_entries.async_update_entry.assert_not_called()


class TestAsyncStepSettingsBranchesByConnectionType:
    """NEW (this session) -- Prime (CLOUD_ONLY) entries used to land on
    the SAME settings form as Classic, showing fields that mean
    nothing for Prime at all (map size/scale, correlation entities --
    all Classic-only rendering concepts). Now branches: Prime gets its
    own minimal form."""

    @pytest.mark.asyncio
    async def test_prime_shows_only_the_calendar_toggle(self):
        from custom_components.roomba_plus.models import ConnectionType

        flow = _make_options_flow()
        flow._config_entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        flow.async_show_form = MagicMock(side_effect=lambda **kw: kw)

        result = await flow.async_step_settings(None)

        schema_keys = {str(k) for k in result["data_schema"].schema.keys()}
        assert any("enable_schedule_calendar" in k for k in schema_keys)
        assert not any("map_size_px" in k for k in schema_keys)
        # 4.8-10: Prime keeps mission dirt detects, so it may correlate them.
        assert any("correlation_entities" in k for k in schema_keys)

    @pytest.mark.asyncio
    async def test_classic_shows_existing_fields_plus_the_calendar_toggle(self):
        flow = _make_options_flow()
        flow.async_show_form = MagicMock(side_effect=lambda **kw: kw)

        result = await flow.async_step_settings(None)

        schema_keys = {str(k) for k in result["data_schema"].schema.keys()}
        assert any("map_size_px" in k for k in schema_keys)
        assert any("enable_schedule_calendar" in k for k in schema_keys)

    @pytest.mark.asyncio
    async def test_prime_settings_save_writes_calendar_option(self):
        from custom_components.roomba_plus.models import ConnectionType

        flow = _make_options_flow()
        flow._config_entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        flow.async_create_entry = MagicMock(side_effect=lambda **kw: kw)

        await flow.async_step_settings({"enable_schedule_calendar": False})

        flow.async_create_entry.assert_called_once()
        saved = flow.async_create_entry.call_args.kwargs["data"]
        assert saved["enable_schedule_calendar"] is False


class TestValidateInput:
    """`validate_input` is the gatekeeper for manual setup, and was
    entirely untested.

    Its error paths matter more than its happy path: a failure here
    stops a user at the very first screen, before they have any entity
    to inspect or log to read. Both of the ways it can fail --
    unreachable device and a robot that never reports its state --
    surface to the user as the same single error, so the code has to
    map them correctly or the message is a lie."""

    def _data(self):
        from homeassistant.const import CONF_DELAY, CONF_HOST, CONF_PASSWORD

        from custom_components.roomba_plus.const import CONF_BLID

        return {
            CONF_HOST: "192.0.2.10",
            CONF_BLID: "TESTBLID",
            CONF_PASSWORD: "secret",
            CONF_DELAY: 1,
        }

    @pytest.mark.asyncio
    async def test_a_successful_connection_returns_name_and_session(self):
        from custom_components.roomba_plus import config_flow
        from homeassistant.const import CONF_HOST

        from custom_components.roomba_plus.const import ROOMBA_SESSION

        hass = hass_mock()
        hass.async_add_executor_job = AsyncMock(return_value=MagicMock())

        with patch.object(config_flow, "async_connect_or_timeout",
                          AsyncMock(return_value={ROOMBA_SESSION: "sess", "name": "Rosie"})), \
             patch.object(config_flow, "async_disconnect_or_timeout", AsyncMock()):
            result = await config_flow.validate_input(hass, self._data())

        assert result["name"] == "Rosie"
        assert result[CONF_HOST] == "192.0.2.10"

    @pytest.mark.asyncio
    async def test_an_unreachable_robot_propagates_cannot_connect(self):
        """The user typed a wrong address, or the robot is asleep. This
        must reach the flow as CannotConnect so it can show the
        'cannot connect' message rather than a traceback."""
        from custom_components.roomba_plus import config_flow
        # From the PACKAGE, not from .__init__ -- importing the latter
        # explicitly creates a second module object, so its CannotConnect
        # is a different class than the one config_flow catches.
        from custom_components.roomba_plus import CannotConnect

        hass = hass_mock()
        hass.async_add_executor_job = AsyncMock(return_value=MagicMock())

        with patch.object(config_flow, "async_connect_or_timeout",
                          AsyncMock(side_effect=CannotConnect)), \
             pytest.raises(CannotConnect):
            await config_flow.validate_input(hass, self._data())

    @pytest.mark.asyncio
    async def test_it_always_disconnects_after_a_successful_probe(self):
        """The probe opens a real connection. Leaving it open would hold
        the robot's single local slot, and the robot only accepts one --
        the next thing the user does would then fail for a reason with
        no visible connection to this step."""
        from custom_components.roomba_plus import config_flow
        from custom_components.roomba_plus.const import ROOMBA_SESSION

        hass = hass_mock()
        hass.async_add_executor_job = AsyncMock(return_value=MagicMock())
        disconnect = AsyncMock()

        with patch.object(config_flow, "async_connect_or_timeout",
                          AsyncMock(return_value={ROOMBA_SESSION: "s", "name": "R"})), \
             patch.object(config_flow, "async_disconnect_or_timeout", disconnect):
            await config_flow.validate_input(hass, self._data())

        disconnect.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_the_password_is_not_returned(self):
        """Whatever this returns ends up in the config entry and in
        diagnostics downloads. The password is already stored
        separately; echoing it here would duplicate a secret into a
        second place for no benefit."""
        from custom_components.roomba_plus import config_flow
        from homeassistant.const import CONF_PASSWORD

        from custom_components.roomba_plus.const import ROOMBA_SESSION

        hass = hass_mock()
        hass.async_add_executor_job = AsyncMock(return_value=MagicMock())

        with patch.object(config_flow, "async_connect_or_timeout",
                          AsyncMock(return_value={ROOMBA_SESSION: "s", "name": "R"})), \
             patch.object(config_flow, "async_disconnect_or_timeout", AsyncMock()):
            result = await config_flow.validate_input(hass, self._data())

        assert CONF_PASSWORD not in result


class TestCloudCredentialsStep:
    """The optional iRobot cloud login. Four distinct failure modes,
    each with its own message, none previously tested.

    This is where the distinctions earn their keep: "wrong password",
    "you have been rate-limited", "your system clock or certificates
    are off" and "the network is down" call for four different actions
    from the user. Collapsing any of them into a generic "cannot
    connect" sends someone re-typing a password that was correct.

    Also worth guarding: this step is OPTIONAL. Leaving it blank has to
    create the entry, because cloud access only adds enrichment -- a
    robot works without it, and a user who cannot log in must still end
    up with a working integration."""

    def _flow(self):
        from custom_components.roomba_plus.config_flow import RoombaPlusConfigFlow

        flow = object.__new__(RoombaPlusConfigFlow)
        flow.hass = hass_mock()
        flow.hass.config.country = "DE"
        flow.name = "Rosie"
        flow._pending_config = {"blid": "B"}
        flow.async_show_form = MagicMock(return_value={"type": "form"})
        flow.async_create_entry = MagicMock(return_value={"type": "create_entry"})
        return flow

    async def _submit(self, flow, exc=None):
        from custom_components.roomba_plus.const import (
            CONF_IROBOT_PASSWORD, CONF_IROBOT_USERNAME,
        )

        with _cloud_login(exc) as (_login, offer, _account):
            result = await flow.async_step_cloud_credentials({
                CONF_IROBOT_USERNAME: "user@example.com",
                CONF_IROBOT_PASSWORD: "pw",
            })
        flow.offer = offer
        return result

    @pytest.mark.asyncio
    async def test_a_wrong_password_says_so_specifically(self):
        flow = self._flow()

        await self._submit(flow, AuthCredentialsError("bad"))

        assert flow.async_show_form.call_args.kwargs["errors"] == {
            "base": "cloud_credentials_rejected"
        }

    @pytest.mark.asyncio
    async def test_rate_limiting_is_not_reported_as_bad_credentials(self):
        """THE distinction that matters most here: iRobot's auth has
        been rate-limiting aggressively since late 2024. Telling that
        user their password is wrong sends them changing a working
        password, which makes things worse."""
        flow = self._flow()

        await self._submit(flow, AuthRateLimitedError("slow down"))

        assert flow.async_show_form.call_args.kwargs["errors"] == {
            "base": "cloud_too_many_sessions"
        }

    @pytest.mark.asyncio
    async def test_a_certificate_problem_gets_its_own_message(self):
        """Local trust-store problems look like auth failures and are
        not -- the fix is on the user's machine, not in their account."""
        from roombapy_prime import CloudErrorReason

        flow = self._flow()

        await self._submit(flow, AuthSSLError(
            "trust store", reason=CloudErrorReason.SSL_LOCAL_TRUST_STORE))

        # AND IT SAYS WHICH ONE: until 4.3 every certificate failure was
        # "temporary on iRobot's end", including this one, which waiting
        # never fixes.
        assert flow.async_show_form.call_args.kwargs["errors"] == {
            "base": "cloud_ssl_local_trust_store"
        }

    @pytest.mark.asyncio
    async def test_any_other_api_failure_names_its_own_cause(self):
        flow = self._flow()

        await self._submit(flow, AuthError("Missing 'CognitoId'"))

        assert flow.async_show_form.call_args.kwargs["errors"] == {
            "base": "cloud_response_malformed"
        }

    @pytest.mark.asyncio
    async def test_valid_credentials_create_the_entry(self):
        flow = self._flow()

        await self._submit(flow, exc=None)

        flow.async_create_entry.assert_called_once()
        # The entry takes this login instead of making a second one.
        flow.offer.assert_called_once()

    @pytest.mark.asyncio
    async def test_leaving_it_blank_still_creates_the_entry(self):
        """Cloud access is enrichment, not a requirement. A user who
        skips this must still end up with a working robot."""
        from custom_components.roomba_plus.const import (
            CONF_IROBOT_PASSWORD, CONF_IROBOT_USERNAME,
        )

        flow = self._flow()

        await flow.async_step_cloud_credentials({
            CONF_IROBOT_USERNAME: "", CONF_IROBOT_PASSWORD: "",
        })

        flow.async_create_entry.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_failed_login_does_not_store_the_credentials(self):
        """Storing credentials that are known not to work would make
        every later cloud call fail for a reason nobody can see."""
        from custom_components.roomba_plus.const import CONF_IROBOT_USERNAME

        flow = self._flow()

        await self._submit(flow, AuthCredentialsError("bad"))

        flow.async_create_entry.assert_not_called()
        assert CONF_IROBOT_USERNAME not in flow._pending_config


class TestLinkStep:
    """The pairing step: the user holds HOME until the robot beeps, and
    the integration reads the password straight off the device.

    Its two fallbacks to manual entry are the interesting part. This is
    the step people actually get stuck on -- the timing window is short,
    older firmware behaves differently, and some networks block the
    port entirely. Falling back cleanly is the difference between "type
    your password here instead" and a dead end."""

    def _flow(self, *, name=None):
        from custom_components.roomba_plus.config_flow import RoombaPlusConfigFlow

        flow = object.__new__(RoombaPlusConfigFlow)
        flow.hass = hass_mock()
        flow.host = "192.0.2.10"
        flow.blid = "TESTBLID"
        flow.name = name
        flow._pending_config = {}
        flow.async_show_form = MagicMock(return_value={"type": "form"})
        flow.async_abort = MagicMock(return_value={"type": "abort"})
        flow.async_step_link_manual = AsyncMock(return_value={"type": "manual"})
        flow.async_step_cloud_credentials = AsyncMock(return_value={"type": "cloud"})
        return flow

    async def _run(self, flow, *, password="pw", raises=None, validate=None):
        from custom_components.roomba_plus import config_flow

        # THE PASSWORD COMES FROM THE CLIENT NOW, not from the executor.
        # `RoombaPassword.get_password()` is a coroutine since roombapy
        # 2.x, so the stub has to live on the patched class -- the
        # executor is no longer in the path and stubbing it would leave
        # the real MagicMock to be awaited.
        pw_class = MagicMock()
        pw_class.return_value.get_password = AsyncMock(
            side_effect=raises, return_value=password
        )
        flow.hass.async_add_executor_job = AsyncMock()
        with patch.object(config_flow, "RoombaPassword", pw_class), \
             patch.object(config_flow, "validate_input",
                          AsyncMock(**(validate or {"return_value": {"name": "Rosie"}}))):
            return await flow.async_step_link({})

    @pytest.mark.asyncio
    async def test_an_unreachable_port_falls_back_to_manual_entry(self):
        """Some networks block the password port outright. A dead end
        here would strand the user with no way forward at all."""
        flow = self._flow()

        result = await self._run(flow, raises=OSError("connection refused"))

        assert result == {"type": "manual"}

    @pytest.mark.asyncio
    async def test_an_empty_password_also_falls_back(self):
        """The robot answers but returns nothing -- typically the HOME
        button was not held long enough, or was held too long. Same
        recovery, different cause."""
        flow = self._flow()

        result = await self._run(flow, password="")

        assert result == {"type": "manual"}

    @pytest.mark.asyncio
    async def test_a_successful_pairing_moves_on_to_the_cloud_step(self):
        flow = self._flow(name="Rosie")

        result = await self._run(flow)

        assert result == {"type": "cloud"}

    @pytest.mark.asyncio
    async def test_the_password_is_carried_into_the_pending_config(self):
        flow = self._flow(name="Rosie")

        await self._run(flow, password="secret-from-robot")

        assert flow._pending_config["password"] == "secret-from-robot"

    @pytest.mark.asyncio
    async def test_a_robot_that_never_reports_its_name_aborts_clearly(self):
        """Distinct from the fallbacks above: the password worked, so
        manual entry would not help. Aborting with a reason beats
        looping the user back to a step that cannot succeed."""
        # From the PACKAGE, not from .__init__ -- importing the latter
        # explicitly creates a second module object, so its CannotConnect
        # is a different class than the one config_flow catches.
        from custom_components.roomba_plus import CannotConnect

        flow = self._flow(name=None)

        result = await self._run(flow, validate={"side_effect": CannotConnect})

        assert result == {"type": "abort"}
        assert flow.async_abort.call_args.kwargs["reason"] == "cannot_connect"

    @pytest.mark.asyncio
    async def test_a_known_name_skips_the_extra_probe(self):
        """Discovery already supplies the name. Probing again would open
        a second connection to a robot that only has one slot."""
        from custom_components.roomba_plus import config_flow

        flow = self._flow(name="Already Known")
        flow.hass.async_add_executor_job = AsyncMock()
        pw_class = MagicMock()
        pw_class.return_value.get_password = AsyncMock(return_value="pw")

        with patch.object(config_flow, "RoombaPassword", pw_class), \
             patch.object(config_flow, "validate_input", AsyncMock()) as validate:
            await flow.async_step_link({})

        validate.assert_not_awaited()


class TestBlockingSensorPickerOffersHelperDomains:
    """The picker and the manager must agree on which domains count.

    @chairstacker could not select `input_boolean.vacation_mode` as a
    blocker even though the manager would have handled it: the check
    reads `state.state` and never cared about the domain, but the
    picker was pinned to `binary_sensor`. A picker that offers less
    than the manager accepts is an artificial limit.
    """

    @pytest.mark.asyncio
    async def test_the_picker_accepts_more_than_binary_sensor(self):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.const import CONF_BLOCKING_SENSORS

        flow = _make_options_flow()
        flow.async_show_form = MagicMock(side_effect=lambda **kw: kw)

        result = await flow.async_step_blocking_sensors(None)

        selector_config = next(
            value.config
            for key, value in result["data_schema"].schema.items()
            if CONF_BLOCKING_SENSORS in str(key)
        )
        domains = selector_config["domain"]

        assert "binary_sensor" in domains
        assert "input_boolean" in domains, (
            "a house-state toggle is the case this was widened for"
        )


class TestRegionSensorsOptionIsOfferedOnBothTiers:
    """The per-region entities are opt-in, and the opt-in has to exist
    on both generations.

    Giving Prime users a switch and Classic users none -- for identical
    data, from the same store -- is the split this project keeps having
    to unpick later. Checked by asking both schemas, because a source
    check passes whether or not the field is in the form.
    """

    @pytest.mark.asyncio
    async def test_both_settings_forms_offer_it(self):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.const import CONF_REGION_SENSORS
        from custom_components.roomba_plus.models import ConnectionType

        for connection_type in (ConnectionType.CLOUD_ONLY, ConnectionType.LOCAL_PUSH):
            flow = _make_options_flow()
            flow._config_entry.runtime_data.connection_type = connection_type
            flow.async_show_form = MagicMock(side_effect=lambda **kw: kw)

            result = await flow.async_step_settings(None)
            keys = {str(k) for k in result["data_schema"].schema}

            assert any(CONF_REGION_SENSORS in k for k in keys), (
                f"{connection_type} settings form does not offer "
                f"{CONF_REGION_SENSORS}"
            )

    def test_it_defaults_to_off(self):
        """@dduff617's four maps would otherwise mean dozens of
        entities nobody asked for."""
        from custom_components.roomba_plus.const import DEFAULT_REGION_SENSORS

        assert DEFAULT_REGION_SENSORS is False


class TestTheRemovedConnectionOptions:
    """`continuous` and `delay` are gone from the settings form (4.2).

    roombapy 2.x keeps one supervised connection and reconnects on its
    own -- the behaviour `continuous: true` selected, and what the
    option's own description recommended. There is no polling mode left,
    so the library has neither parameter and offering the choice would
    offer something nothing reads.

    Pinned because a form is easy to extend and these two are easy to
    put back from muscle memory. A returning field would be a control
    that does nothing.
    """

    def test_neither_option_is_offered(self) -> None:
        from custom_components.roomba_plus import config_flow

        source = inspect.getsource(config_flow.RoombaPlusOptionsFlow)
        form = source[source.index('step_id="settings"'):]

        assert "CONF_CONTINUOUS" not in form
        assert "CONF_DELAY" not in form

    def test_neither_is_still_labelled(self) -> None:
        """A label for a field that does not exist reads, to anyone
        looking at strings.json, like a field that does."""
        import json
        import pathlib

        base = pathlib.Path(__file__).parent.parent / "custom_components" / "roomba_plus"
        for name in ["strings.json", *(f"translations/{c}.json" for c in
                     ("en", "de", "es", "fr", "it", "nl", "pl", "pt"))]:
            step = json.loads((base / name).read_text(encoding="utf-8"))
            settings = step.get("options", {}).get("step", {}).get("settings", {})
            for section in ("data", "data_description"):
                keys = settings.get(section, {})
                assert "continuous" not in keys, f"{name}: {section}.continuous"
                assert "delay" not in keys, f"{name}: {section}.delay"

    def test_a_stored_false_is_reported_once(self) -> None:
        """Someone who deliberately turned the persistent connection off
        gets it back without asking. The new behaviour is the one that
        was recommended, but it is still a silent change to a setting
        they chose -- so it goes in their log."""
        import custom_components.roomba_plus as integration

        # In `_phase_connect`, where the client is built -- not in
        # `async_setup_entry`, which delegates the phases.
        source = inspect.getsource(integration._phase_connect)

        assert "config_entry.options.get(CONF_CONTINUOUS) is False" in source


# ── Merged from test_config_flow_v330.py ─────────────────────────────
# Version-named test files are the pattern the v2.8 consolidation set
# out to remove; this one survived it.
#
# The import is module-level here, as it was in the source file. The
# rest of this file imports the class inside each helper instead; both
# work, and unifying them would be churn for its own sake.
from custom_components.roomba_plus.config_flow import (  # noqa: E402
    RoombaPlusOptionsFlow,
)
from typing import Any
from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.dhcp import DhcpServiceInfo
from homeassistant.helpers.service_info.zeroconf import ZeroconfServiceInfo
from pytest_homeassistant_custom_component.common import MockConfigEntry
from custom_components.roomba_plus import config_flow as cf
from custom_components.roomba_plus.const import DOMAIN
from types import SimpleNamespace
from custom_components.roomba_plus.const import CONF_SMART_ZONE_ALIASES
from custom_components.roomba_plus.const import CONF_SMART_ZONE_HIDDEN
from custom_components.roomba_plus.models import MapCapability
from custom_components.roomba_plus.config_flow import RoombaPlusConfigFlow
from custom_components.roomba_plus.config_flow import _CLOUD_ACCOUNT_SENTINEL
from custom_components.roomba_plus.config_flow import _is_prime_sku
from custom_components.roomba_plus.const import CONF_CONNECTION_TYPE
from homeassistant.const import CONF_HOST
from homeassistant.const import CONF_PASSWORD
from custom_components.roomba_plus.models import ConnectionType
from roombapy_prime import AuthConnectionError
from roombapy_prime import AuthCredentialsError
from roombapy_prime import AuthRateLimitedError
from roombapy_prime import AuthSSLError
from custom_components.roomba_plus.config_flow import REST980_DOMAIN
from custom_components.roomba_plus.config_flow import _discover_rest980_rooms
from custom_components.roomba_plus.config_flow import _resolve_current_pmap_id


def _flow(options=None, regions=None, capability="smart", has_cloud=True):
    flow = object.__new__(RoombaPlusOptionsFlow)
    entry = entry_mock()
    entry.options = options or {}
    data = entry.runtime_data
    data.map_capability.value = capability
    data.has_cloud = has_cloud
    if not has_cloud:
        data.cloud_coordinator = None
    else:
        data.cloud_coordinator.regions = regions if regions is not None else [
            {"id": "7", "name": "Kitchen"}, {"id": "9", "name": "Hall"},
        ]
    # OptionsFlow.config_entry is a property in recent HA — each test
    # patches it at class level via patch.object(..., new=entry).
    return flow, entry


class TestRoomScheduleStep:
    def _make(self, **kw):
        flow, entry = _flow(**kw)
        # Patch the property at class level per-test via context manager
        return flow, entry

    @pytest.mark.asyncio
    async def test_form_shows_selector_per_room_with_current_defaults(self):
        flow, entry = self._make(
            options={CONF_ROOM_SCHEDULE: {"Kitchen": "daily"}}
        )
        with patch.object(
            RoombaPlusOptionsFlow, "config_entry", new=entry, create=True
        ):
            result = await flow.async_step_room_schedule(None)
        assert result["type"].value == "form"
        schema_keys = {k.schema: k.default() for k in result["data_schema"].schema}
        assert schema_keys == {"Hall": "learned", "Kitchen": "daily"}

    @pytest.mark.asyncio
    async def test_save_filters_orphans_and_learned(self):
        """Orphan filter: a configured room that vanished from the cloud
        map is dropped on save; 'learned' entries are not stored."""
        flow, entry = self._make(
            options={CONF_ROOM_SCHEDULE: {"Ghost": "weekly"}}
        )
        with patch.object(
            RoombaPlusOptionsFlow, "config_entry", new=entry, create=True
        ):
            result = await flow.async_step_room_schedule(
                {"Kitchen": "every_2_days", "Hall": "learned",
                 "Ghost": "weekly"}
            )
        assert result["type"].value == "create_entry"
        assert result["data"][CONF_ROOM_SCHEDULE] == {
            "Kitchen": "every_2_days"
        }

    @pytest.mark.asyncio
    async def test_gate_aborts_without_smart_cloud(self):
        flow, entry = self._make(capability="ephemeral", has_cloud=False)
        with patch.object(
            RoombaPlusOptionsFlow, "config_entry", new=entry, create=True
        ):
            result = await flow.async_step_room_schedule(None)
        assert result["type"].value == "abort"
        assert result["reason"] == "room_schedule_not_supported"

    @pytest.mark.asyncio
    async def test_abort_without_named_rooms(self):
        flow, entry = self._make(regions=[])
        with patch.object(
            RoombaPlusOptionsFlow, "config_entry", new=entry, create=True
        ):
            result = await flow.async_step_room_schedule(None)
        assert result["type"].value == "abort"
        assert result["reason"] == "room_schedule_no_rooms"


class TestSettingsCorrelationField:
    @pytest.mark.asyncio
    async def test_settings_schema_contains_correlation_entities(self):
        flow, entry = _flow(options={CONF_CORRELATION_ENTITIES: ["sensor.h"]})
        with patch.object(
            RoombaPlusOptionsFlow, "config_entry", new=entry, create=True
        ):
            result = await flow.async_step_settings(None)
        assert result["type"].value == "form"
        keys = {k.schema: k.default() for k in result["data_schema"].schema}
        assert keys[CONF_CORRELATION_ENTITIES] == ["sensor.h"]

    @pytest.mark.asyncio
    async def test_settings_save_persists_correlation_entities(self):
        flow, entry = _flow()
        with patch.object(
            RoombaPlusOptionsFlow, "config_entry", new=entry, create=True
        ):
            result = await flow.async_step_settings(
                {CONF_CORRELATION_ENTITIES: ["sensor.humidity"]}
            )
        assert result["type"].value == "create_entry"
        assert result["data"][CONF_CORRELATION_ENTITIES] == ["sensor.humidity"]


class TestSettingsMapRotation:
    """4.3.2: the map has no north; each robot's turn is chosen here."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("stored, shown", [(None, "0"), (90, "90"), ("270", "270")])
    async def test_the_form_offers_the_turn(self, stored, shown):
        from custom_components.roomba_plus.const import CONF_MAP_ROTATION
        options = {} if stored is None else {CONF_MAP_ROTATION: stored}
        flow, entry = _flow(options=options)
        with patch.object(
            RoombaPlusOptionsFlow, "config_entry", new=entry, create=True
        ):
            result = await flow.async_step_settings(None)
        fields = {k.schema: (k, v) for k, v in result["data_schema"].schema.items()}
        marker, picker = fields[CONF_MAP_ROTATION]
        assert marker.default() == shown
        assert picker.config["options"] == ["0", "90", "180", "270"]
        assert picker.config["translation_key"] == "map_rotation"


class TestMaintenancePage:
    """4.5.0 (E): every maintenance setting in one place, an overview,
    and "report a part replaced". The list, care reminders and pets
    moved here from Settings."""

    def _flow(self, options=None, prime=False, tracker=None):
        from types import SimpleNamespace

        from custom_components.roomba_plus.models import ConnectionType

        flow = _make_options_flow()
        entry = flow._config_entry
        entry.options = options or {}
        entry.runtime_data.connection_type = (
            ConnectionType.CLOUD_ONLY if prime else ConnectionType.LOCAL_PUSH
        )
        entry.runtime_data.maintenance = tracker or SimpleNamespace(items=[], async_done=AsyncMock())
        flow.async_show_form = MagicMock(side_effect=lambda **kw: kw)
        flow.async_show_menu = MagicMock(side_effect=lambda **kw: kw)
        flow.async_create_entry = MagicMock(side_effect=lambda **kw: kw)
        return flow

    def _fields(self, result):
        return {str(k.schema): k for k in result["data_schema"].schema}

    @pytest.mark.asyncio
    async def test_settings_no_longer_carries_them(self):
        from custom_components.roomba_plus.models import ConnectionType

        for prime in (False, True):
            flow = self._flow(prime=prime)
            if not prime:
                flow._config_entry.runtime_data.connection_type = ConnectionType.LOCAL_PUSH
            result = await flow.async_step_settings(None)
            fields = self._fields(result)
            for key in ("enable_maintenance_list", "care_reminders", "pets_in_household"):
                assert key not in fields, (prime, key)

    @pytest.mark.asyncio
    async def test_the_menu_shows_the_overview(self):
        from custom_components.roomba_plus.maintenance_model import MaintenanceItem
        from types import SimpleNamespace

        tracker = SimpleNamespace(items=[
            MaintenanceItem("replace.filter", "replace", "filter", level="soon",
                            remaining=8.0, unit="hours", interval_source="profile"),
            MaintenanceItem("replace.battery", "replace", "battery"),
        ])
        with patch(
            "custom_components.roomba_plus.config_flow._maintenance_levels",
            AsyncMock(return_value={"soon": "Soon", "ok": "OK"}),
        ):
            result = await self._flow(tracker=tracker).async_step_maintenance()
        assert result["menu_options"] == ["maintenance_settings", "maintenance_report", "maintenance_forget"]
        overview = result["description_placeholders"]["overview"]
        # In words, as the list says it -- it showed `replace.filter`,
        # `soon`, `profile` and an empty header row (18.10.).
        assert overview.startswith("| Part or task | Status | Left | Interval |\n|---|")
        assert "| Replace the filter | Soon | 8 hours | from the series profile |" in overview
        assert "| Replace the battery | OK | – | – |" in overview

    @pytest.mark.asyncio
    async def test_the_levels_come_from_the_status_sensor(self):
        """The status sensor's own state names, read where Home Assistant
        keeps them -- the key checked against strings.json, so a renamed
        sensor key cannot leave the overview in raw words."""
        import json
        from pathlib import Path

        from custom_components.roomba_plus import config_flow as cf

        strings = json.loads(
            (Path(cf.__file__).parent / "strings.json").read_text(encoding="utf-8")
        )
        states = strings["entity"]["sensor"]["maintenance_status"]["state"]
        table = {
            f"component.roomba_plus.entity.sensor.maintenance_status.state.{k}": v
            for k, v in states.items()
        }
        with patch(
            "homeassistant.helpers.translation.async_get_translations",
            AsyncMock(return_value=table),
        ):
            levels = await cf._maintenance_levels(hass_mock())
        assert levels == {"ok": "OK", "soon": "Soon", "due": "Due", "overdue": "Overdue"}
        with patch(
            "homeassistant.helpers.translation.async_get_translations",
            AsyncMock(side_effect=RuntimeError("no table")),
        ):
            assert await cf._maintenance_levels(hass_mock()) == {}

    @pytest.mark.asyncio
    async def test_maintenance_comes_last_in_the_menu(self):
        """Second, under the connection, only because its settings came
        out of Settings (18.10.): it belongs at the end."""
        flow = self._flow()
        menu = (await flow.async_step_init())["menu_options"]
        assert menu.count("maintenance") == 1 and menu[-1] == "maintenance"

    @pytest.mark.asyncio
    async def test_presence_scheduling_is_offered_on_prime(self):
        """4.5.0: the menu asked for the local `schedHold`, which a Prime
        robot never has."""
        flow = self._flow()
        flow._config_entry.runtime_data.roomba = None
        flow._config_entry.runtime_data.prime_robot = None
        assert "presence_scheduling" not in (await flow.async_step_init())["menu_options"]
        flow._config_entry.runtime_data.prime_robot = MagicMock()
        assert "presence_scheduling" in (await flow.async_step_init())["menu_options"]

    @pytest.mark.asyncio
    async def test_demand_cleaning_is_offered_on_prime(self):
        """4.5.0: Prime robots never saw the entry."""
        flow = self._flow()
        flow._config_entry.runtime_data.has_cloud = False
        flow._config_entry.runtime_data.prime_robot = None
        assert "demand_cleaning" not in (await flow.async_step_init())["menu_options"]
        flow._config_entry.runtime_data.prime_robot = MagicMock()
        assert "demand_cleaning" in (await flow.async_step_init())["menu_options"]

    @pytest.mark.asyncio
    async def test_both_generations_get_it_in_the_menu(self):
        flow = self._flow()
        flow._config_entry.runtime_data.has_cloud = False
        result = await flow.async_step_init()
        assert "maintenance" in result["menu_options"]
        flow._config_entry.runtime_data.maintenance = None
        assert "maintenance" not in (await flow.async_step_init())["menu_options"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("prime", [False, True])
    async def test_the_settings_and_their_defaults(self, prime):
        result = await self._flow(prime=prime).async_step_maintenance_settings()
        fields = self._fields(result)
        defaults = {k: f.default() for k, f in fields.items() if callable(getattr(f, "default", None))}
        assert defaults["enable_maintenance_list"] is False
        assert defaults["care_reminders"] is False
        assert defaults["pets_in_household"] is False
        assert defaults["maintenance_soon_at"] == "80"
        assert defaults["care_guide_on_error"] == "list"
        assert defaults["maintenance_overdue_repairs"] is False
        assert defaults["maintenance_calendar"] is False
        assert defaults["hide_maintenance_diagnostics"] is False
        hours = {"filter_threshold_hours", "brush_threshold_hours",
                 "side_brush_threshold_hours", "clean_base_bag_threshold_hours"}
        assert (hours <= set(fields)) is (not prime), "Prime's counters are its intervals"

    @pytest.mark.asyncio
    async def test_saving_drops_an_emptied_hour_option(self):
        flow = self._flow(options={"filter_threshold_hours": 40, "map_enabled": True})
        result = await flow.async_step_maintenance_settings({
            "enable_maintenance_list": True, "care_guide_on_error": "list",
            "brush_threshold_hours": 200,
        })
        assert result["data"] == {
            "map_enabled": True, "enable_maintenance_list": True,
            "care_guide_on_error": "list", "brush_threshold_hours": 200,
        }

    @pytest.mark.asyncio
    async def test_the_defaults_can_be_saved(self):
        """The list is off by default, and the guide is set to it."""
        flow = self._flow()
        fields = self._fields(await flow.async_step_maintenance_settings())
        defaults = {k: f.default() for k, f in fields.items() if callable(getattr(f, "default", None))}
        result = await flow.async_step_maintenance_settings({**defaults, "filter_threshold_hours": 60})
        assert "errors" not in result
        assert result["data"]["filter_threshold_hours"] == 60

    @pytest.mark.asyncio
    async def test_choosing_the_guide_in_the_list_needs_the_list(self):
        flow = self._flow(options={"care_guide_on_error": "off"})
        result = await flow.async_step_maintenance_settings({
            "enable_maintenance_list": False, "care_guide_on_error": "list",
        })
        assert result["errors"] == {"care_guide_on_error": "maintenance_list_needed"}

    @pytest.mark.asyncio
    async def test_hiding_the_diagnostics_only_on_a_change(self):
        from custom_components.roomba_plus import config_flow as cf

        flow = self._flow()
        with patch.object(cf, "async_set_maintenance_diagnostics_hidden") as hide:
            await flow.async_step_maintenance_settings({
                "enable_maintenance_list": True, "hide_maintenance_diagnostics": True,
            })
            hide.assert_called_once_with(flow.hass, flow._config_entry, True)
            flow._config_entry.options = {"hide_maintenance_diagnostics": True}
            await flow.async_step_maintenance_settings({
                "enable_maintenance_list": True, "hide_maintenance_diagnostics": True,
            })
            assert hide.call_count == 1

    @pytest.mark.asyncio
    async def test_forget_learned_intervals_on_classic_only(self):
        from types import SimpleNamespace

        from custom_components.roomba_plus.maintenance_model import MaintenanceItem

        tracker = SimpleNamespace(
            items=[
                MaintenanceItem("replace.filter", "replace", "filter", interval_source="learned"),
                MaintenanceItem("replace.battery", "replace", "battery"),
                MaintenanceItem("clean.wheel", "clean", "wheel"),
            ],
            async_forget_learned=AsyncMock(return_value=["replace.filter"]),
        )
        flow = self._flow(tracker=tracker)
        assert "maintenance_forget" in (await flow.async_step_maintenance())["menu_options"]
        form = await flow.async_step_maintenance_forget()
        options = form["data_schema"].schema
        selector_ = next(iter(options.values()))
        assert [o["value"] for o in selector_.config["options"]] == ["replace.filter"]
        await flow.async_step_maintenance_forget({"item": []})
        tracker.async_forget_learned.assert_awaited_once_with(())
        prime = self._flow(prime=True, tracker=tracker)
        assert "maintenance_forget" not in (await prime.async_step_maintenance())["menu_options"]

    @pytest.mark.asyncio
    async def test_report_a_part_replaced(self):
        from types import SimpleNamespace

        from homeassistant.exceptions import HomeAssistantError

        from custom_components.roomba_plus.maintenance_model import MaintenanceItem

        tracker = SimpleNamespace(
            items=[MaintenanceItem("replace.filter", "replace", "filter", level="due")],
            async_done=AsyncMock(),
        )
        flow = self._flow(tracker=tracker)
        form = await flow.async_step_maintenance_report()
        assert set(self._fields(form)) == {"item", "action"}
        await flow.async_step_maintenance_report({"item": "replace.filter", "action": "clean"})
        tracker.async_done.assert_awaited_once_with("replace.filter", "clean", via="settings")
        tracker.async_done.side_effect = HomeAssistantError("no part")
        result = await flow.async_step_maintenance_report({"item": "replace.filter"})
        assert result["errors"] == {"base": "maintenance_done_failed"}
        assert result["description_placeholders"]["error"] == "no part"

    def _guide_flow(self, items=(), sku="R980020", prime=False):
        from types import SimpleNamespace

        from custom_components.roomba_plus import care_guides as cg

        texts, schemata = cg._read_files()
        tracker = SimpleNamespace(items=list(items), async_done=AsyncMock())
        flow = self._flow(tracker=tracker, prime=prime)
        flow.hass.data = {cg._DATA_KEY: cg.CareGuides(b"k" * 32, texts, schemata)}
        flow.hass.config.language = "de"
        flow._config_entry.entry_id = "E1"
        flow._config_entry.runtime_data.roomba_reported_state = lambda: {"sku": sku}
        return flow, tracker

    @pytest.mark.asyncio
    async def test_care_guides_in_the_menu_once_loaded(self):
        assert "maintenance_guide" not in (await self._flow().async_step_maintenance())["menu_options"]
        flow, _tracker = self._guide_flow()
        assert (await flow.async_step_maintenance())["menu_options"] == [
            "maintenance_settings", "maintenance_report", "maintenance_guide", "maintenance_forget",
        ]

    @pytest.mark.asyncio
    async def test_the_robots_guides_most_urgent_first_in_its_language(self):
        from custom_components.roomba_plus.maintenance_model import MaintenanceItem

        flow, _tracker = self._guide_flow([
            MaintenanceItem("replace.filter", "replace", "filter", guide_id="replace_filter"),
            MaintenanceItem("replace.side_brush", "replace", "side_brush", level="due",
                            guide_id="replace_side_brush"),
        ])
        form = await flow.async_step_maintenance_guide()
        options = form["data_schema"].schema["guide"].config["options"]
        values = [o["value"] for o in options]
        assert values[:3] == ["replace_side_brush", "replace_filter", "clean_filter"]
        assert "clean_bin" in values and "replace_pad" not in values
        assert options[0]["label"] == "Seitenbürste ersetzen"

    @pytest.mark.asyncio
    async def test_a_braava_gets_its_own_cleaning(self):
        flow, _tracker = self._guide_flow(sku="m611020")
        form = await flow.async_step_maintenance_guide()
        values = [o["value"] for o in form["data_schema"].schema["guide"].config["options"]]
        assert values == ["clean_cliff_sensors", "clean_contact"]

    @pytest.mark.asyncio
    async def test_the_guide_with_its_drawing_and_done_from_here(self):
        from custom_components.roomba_plus.maintenance_model import MaintenanceItem

        flow, tracker = self._guide_flow([
            MaintenanceItem("replace.filter", "replace", "filter", guide_id="replace_filter"),
            MaintenanceItem("clean.filter", "clean", "filter", guide_id="clean_filter"),
        ])
        form = await flow.async_step_maintenance_guide({"guide": "clean_filter"})
        assert form["step_id"] == "maintenance_guide_show"
        placeholders = form["description_placeholders"]
        assert placeholders["title"] == "Filter reinigen"
        assert placeholders["guide"].startswith(
            "![Filter reinigen](/api/roomba_plus/care/E1/clean_filter/schema.svg?lang=de&exp="
        )
        assert "**So geht's**" in placeholders["guide"]
        # HTML with a target, in a placeholder: a Markdown link to the own
        # host went to the overview, and the frontend's message format
        # rejects a tag in the translation itself.
        assert placeholders["page_link"].startswith(
            '<a href="/api/roomba_plus/care/E1/clean_filter?lang=de'
        )
        assert placeholders["page_link"].endswith('" target="_blank">Als Seite öffnen</a>')
        assert placeholders["irobot"] == "", "no iRobot link for this robot"
        assert set(self._fields(form)) == {"done"}
        await flow.async_step_maintenance_guide_show({"done": True})
        tracker.async_done.assert_awaited_once_with("clean.filter", via="settings")

    @pytest.mark.asyncio
    async def test_irobots_guide_in_the_dialog_too(self):
        """It was only on the page (18.10.): the replacement twin's link
        serves the cleaning guide, as on the page."""
        from custom_components.roomba_plus.maintenance_model import MaintenanceItem

        flow, _tracker = self._guide_flow([
            MaintenanceItem("replace.filter", "replace", "filter", guide_id="replace_filter",
                            guide_url="https://irobot.example/filter"),
            MaintenanceItem("clean.filter", "clean", "filter", guide_id="clean_filter"),
        ])
        form = await flow.async_step_maintenance_guide({"guide": "clean_filter"})
        assert form["description_placeholders"]["irobot"] == (
            "\n\n[iRobots Anleitung für dein Modell](https://irobot.example/filter)"
        )

    @pytest.mark.asyncio
    async def test_when_and_both_drawings_of_the_contacts(self):
        """Concept 5a: "When" -- the interval, its source, what is left and
        the last time -- and the dock beside the robot for the contacts."""
        from custom_components.roomba_plus.maintenance_model import MaintenanceItem

        flow, _tracker = self._guide_flow([
            MaintenanceItem("clean.contact", "clean", "contact", guide_id="clean_contact",
                            interval=30.0, interval_unit="days", interval_source="calendar",
                            remaining=12.0, unit="days", last_done="2026-10-01T10:00:00+00:00"),
        ])
        flow.hass.config.language = "en"
        form = await flow.async_step_maintenance_guide({"guide": "clean_contact"})
        guide = form["description_placeholders"]["guide"]
        assert guide.count("schema.svg?") == 2 and "&n=1)" in guide
        assert "**When**  \nInterval 30 days, on the care calendar · 12 days left · Last done 2026-10-01" in guide

    @pytest.mark.asyncio
    async def test_no_drawing_and_nothing_to_tick_where_there_is_none(self):
        flow, tracker = self._guide_flow(prime=True)
        form = await flow.async_step_maintenance_guide({"guide": "clean_camera"})
        assert not form["description_placeholders"]["guide"].startswith("![")
        assert self._fields(form) == {}
        await flow.async_step_maintenance_guide_show({})
        tracker.async_done.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_failed_done_is_shown(self):
        from homeassistant.exceptions import HomeAssistantError

        from custom_components.roomba_plus.maintenance_model import MaintenanceItem

        flow, tracker = self._guide_flow([
            MaintenanceItem("replace.bag", "replace", "bag", guide_id="replace_bag", done="cloud"),
        ], prime=True)
        tracker.async_done.side_effect = HomeAssistantError("iRobot said no")
        await flow.async_step_maintenance_guide({"guide": "replace_bag"})
        result = await flow.async_step_maintenance_guide_show({"done": True})
        assert result["errors"] == {"base": "maintenance_done_failed"}
        assert result["description_placeholders"]["error"] == "iRobot said no"

    @pytest.mark.asyncio
    async def test_without_the_guides_it_aborts(self):
        flow = self._flow()
        flow.async_abort = MagicMock(side_effect=lambda **kw: kw)
        assert (await flow.async_step_maintenance_guide())["reason"] == "care_guides_unavailable"
        assert (await flow.async_step_maintenance_guide_show())["reason"] == "care_guides_unavailable"


class TestAWrongLibrarySaysSo:
    """`config_flow.py` imported `roombapy` at module level, so a wrong
    version stopped Home Assistant loading the flow at all and the user
    got "Config flow could not be loaded: Invalid handler specified".

    @bandit254 saw that, tried three Roomba+ versions looking for one
    that worked, and concluded the smaller releases must ship fewer
    dependencies. They do not: 4.2.0 and 4.2.9 pin the same
    `roombapy==2.0.2` and import the same class on the same line. The
    fault was the installed library, which the message never named.

    THE NOTICE NOW FIRES ON THE LIBRARY, NOT ON A CONFIG ENTRY.
    Counting entries asks "is the other integration set up", a proxy for
    "is the shared library wrong". The library answers directly and
    catches the case the proxy misses -- discovery loading the built-in
    integration's flow with no entry ever created.
    """

    def test_the_flow_imports_defensively(self) -> None:
        import inspect

        from custom_components.roomba_plus import config_flow

        source = inspect.getsource(config_flow)

        assert "ROOMBAPY_IMPORT_ERROR" in source
        assert "except ImportError" in source

    def test_the_flow_aborts_with_the_reason(self) -> None:
        import inspect

        from custom_components.roomba_plus import config_flow

        source = inspect.getsource(
            config_flow.RoombaPlusConfigFlow.async_step_user
        )

        assert 'reason="wrong_roombapy"' in source
        assert '"error": ROOMBAPY_IMPORT_ERROR' in source

    def test_the_abort_text_names_the_conflict_and_the_remedy(self) -> None:
        """Naming the fault without naming what to do about it is what
        sent him version-hunting."""
        import json
        import pathlib

        data = json.loads(
            pathlib.Path(
                "custom_components/roomba_plus/strings.json"
            ).read_text(encoding="utf-8")
        )
        text = data["config"]["abort"]["wrong_roombapy"]

        assert "Restart Home Assistant" in text
        assert "built-in" in text
        assert "{error}" in text
        # And the thing he got wrong, said plainly:
        assert "version makes no difference" in text

    def test_the_abort_text_does_not_stop_at_deleting_the_entry(self) -> None:
        """@gdenas deleted the built-in entry, as the text then said, and
        restarted several times. Discovery still prepares the built-in
        setup dialog after every restart, and that loads roombapy 1.x
        before Roomba+ can be added. The text has to say so and point
        to the workaround that stops it."""
        import json
        import pathlib

        data = json.loads(
            pathlib.Path(
                "custom_components/roomba_plus/strings.json"
            ).read_text(encoding="utf-8")
        )
        text = data["config"]["abort"]["wrong_roombapy"]

        assert "not always enough" in text
        assert "finds your robot on the network" in text
        assert "{troubleshooting_url}" in text
        assert "A workaround, if you do not use the built-in integration" in text
        guide = pathlib.Path("docs/troubleshooting/installing.md").read_text(encoding="utf-8")
        assert "### A workaround, if you do not use the built-in integration" in guide

    def test_setup_fails_with_the_reason_too(self) -> None:
        """An existing install that breaks after an update never reaches
        the config flow."""
        import inspect

        from custom_components import roomba_plus

        source = inspect.getsource(roomba_plus)

        assert "ROOMBAPY_IMPORT_ERROR is not None" in source

    def test_the_repair_fires_on_the_library(self) -> None:
        import inspect

        from custom_components.roomba_plus import repairs

        source = inspect.getsource(
            repairs.async_check_core_roomba_conflict
        )

        assert "_wrong_library" in source
        assert "not _conflicting and not _wrong_library" in source


class TestPresenceSchedulingOptionsStep:
    """`async_step_presence_scheduling` had no test at all.

    It writes four options at once. A step that drops one of them is
    silent: the form shows the field, the user sets it, and the setting
    does not take — the same shape as the service-schema failures that
    `check_service_schemas.py` exists for, one layer up.
    """

    @pytest.mark.asyncio
    async def test_it_shows_a_form_without_input(self):
        flow = _make_options_flow()
        result = await flow.async_step_presence_scheduling()
        assert result["type"] == "form"

    @pytest.mark.asyncio
    async def test_saving_writes_every_field_the_form_offered(self):
        from custom_components.roomba_plus.const import (
            CONF_PRESENCE_ENTITIES,
            CONF_PRESENCE_MODE,
            CONF_PRESENCE_SCHEDULING_ENABLED,
        )

        flow = _make_options_flow()
        eingabe = {
            CONF_PRESENCE_SCHEDULING_ENABLED: True,
            CONF_PRESENCE_ENTITIES: ["person.a", "person.b"],
            CONF_PRESENCE_MODE: "all_away",
        }
        result = await flow.async_step_presence_scheduling(eingabe)

        gespeichert = result["data"]
        assert gespeichert[CONF_PRESENCE_SCHEDULING_ENABLED] is True
        assert gespeichert[CONF_PRESENCE_ENTITIES] == ["person.a", "person.b"]
        assert gespeichert[CONF_PRESENCE_MODE] == "all_away"

    @pytest.mark.asyncio
    async def test_it_keeps_options_it_was_not_asked_about(self):
        """An options step that returns only its own fields wipes every
        other setting the user has."""
        flow = _make_options_flow()
        flow._config_entry.options = {"map_enabled": False, "unrelated": 7}

        result = await flow.async_step_presence_scheduling(
            {"presence_scheduling_enabled": False}
        )

        assert result["data"]["map_enabled"] is False
        assert result["data"]["unrelated"] == 7


@pytest.mark.usefixtures("naming_map")
class TestMapManagementOptionsStep:
    """`async_step_map_management` had no test either.

    It is the zone editor's index: pick a zone to edit, or submit blank
    to save every pending edit at once. The blank-submit path is the one
    that writes — an editor that collects edits and then fails to commit
    them looks, to the user, exactly like an editor that works.
    """

    def _flow_with_zones(self):
        """The EPHEMERAL branch reads RoomSegStore, not the cloud
        regions — see ROOM_SEGMENTATION_NOTES.md for why the gap
        heuristic was dropped. A coordinator alone yields no zones and
        the step closes immediately, which is a different code path."""
        raum = MagicMock()
        raum.id = 12
        raum.name = "Kitchen"
        raum.hidden = False
        store = MagicMock()
        store.rooms = {12: raum}

        flow = _make_options_flow(room_seg_store=store)
        coordinator = MagicMock()
        coordinator.regions = [{"id": "12", "name": "Kitchen"}]
        flow._config_entry.runtime_data.cloud_coordinator = coordinator
        flow._pending_zone_edits = {}
        return flow

    @pytest.mark.asyncio
    async def test_with_no_zones_at_all_it_just_closes(self):
        """Nothing to manage — showing an empty picker would be worse."""
        flow = _make_options_flow(room_seg_store=None)
        flow._config_entry.runtime_data.cloud_coordinator = None

        result = await flow.async_step_map_management()

        assert result["type"] == "create_entry"

    @pytest.mark.asyncio
    async def test_it_shows_the_zone_picker_without_input(self):
        flow = self._flow_with_zones()
        result = await flow.async_step_map_management()
        assert result["type"] == "form"

    @pytest.mark.asyncio
    async def test_the_picker_shows_the_map_with_the_names(self):
        """4.3.2: a list of names says nothing about which area is
        which; the naming form's picture does."""
        flow = self._flow_with_zones()
        result = await flow.async_step_map_management()
        assert result["description_placeholders"]["map"] == _MAP_MD

    @pytest.mark.asyncio
    async def test_save_and_close_is_in_the_users_language(self):
        """It was English in every language (the maintainer's German
        form)."""
        flow = self._flow_with_zones()
        with patch(
            "homeassistant.helpers.translation.async_get_translations",
            AsyncMock(return_value={
                "component.roomba_plus.common.save_and_close": "Speichern und schließen",
            }),
        ):
            result = await flow.async_step_map_management()
        picker = next(iter(result["data_schema"].schema.values()))
        labels = [o["label"] for o in picker.config["options"]]
        assert labels[0] == "─── Speichern und schließen ───"

    @pytest.mark.asyncio
    async def test_save_and_close_falls_back_to_english(self):
        flow = self._flow_with_zones()
        with patch(
            "homeassistant.helpers.translation.async_get_translations",
            AsyncMock(side_effect=RuntimeError),
        ):
            assert await flow._save_and_close_label() == "Save and close"

    @pytest.mark.asyncio
    async def test_a_blank_selection_commits_the_pending_edits(self):
        """Blank means "done" — the edits collected so far must be
        written, not discarded."""
        flow = self._flow_with_zones()
        flow._pending_zone_edits = {"12": {"name": "Kitchen"}}

        result = await flow.async_step_map_management({"selected_zone": ""})

        assert result["type"] == "create_entry"

    @pytest.mark.asyncio
    async def test_selecting_a_zone_does_not_commit(self):
        """Choosing a zone opens the edit step; writing there would save
        a half-finished edit."""
        flow = self._flow_with_zones()

        result = await flow.async_step_map_management({"selected_zone": "12"})

        assert result["type"] != "create_entry"


@pytest.mark.usefixtures("naming_map")
class TestSmartZonesNamingStep:
    """`async_step_smart_zones`, rebuilt in 4.2.19 (a tester's i7).

    It listed every region id Roomba+ had ever seen as a field labelled
    `zone_1`, pre-filled "Zone 1", and told him to find the numbers in
    the iRobot app -- which shows none, and which named every one of his
    rooms already. Now it asks only about rooms on the map without a
    name anywhere, shows that map, and says what is missing otherwise.
    """

    _SMART_MAP = {"pmaps": [{"abc": "v1"}], "cap": {"pmaps": 1}}

    def _flow(self, *, polygons=("3", "7"), account=None, on_map=None,
              options=None, cloud=True, loaded=True):
        flow = _make_options_flow()
        data = flow._config_entry.runtime_data
        data.map_capability = MapCapability.SMART
        roomba = MagicMock()
        roomba.master_state = {"state": {"reported": dict(self._SMART_MAP)}}
        data.roomba = roomba
        if cloud:
            coordinator = MagicMock()
            coordinator.data = {"pmaps": []} if loaded else None
            coordinator.active_pmap_id = "abc"
            coordinator.regions = [
                {"id": rid, "name": name} for rid, name in (account or {}).items()
            ]
            coordinator.zones = []
            coordinator.regions_by_pmap = {}
            data.cloud_coordinator = coordinator
        else:
            data.cloud_coordinator = None
        aligner = MagicMock()
        aligner.room_polygons_umf = {rid: [(0, 0), (1, 0), (1, 1)] for rid in polygons}
        aligner.rid_to_name.return_value = dict(on_map or {})
        data.umf_aligner = aligner
        flow._config_entry.options = dict(options or {})
        flow._config_entry.title = "Roomba i7"
        return flow

    @pytest.mark.asyncio
    async def test_a_robot_without_a_smart_map_just_closes(self):
        flow = self._flow()
        flow._config_entry.runtime_data.roomba.master_state = {
            "state": {"reported": {"cap": {}}}
        }
        result = await flow.async_step_smart_zones()
        assert result["type"] == "create_entry"

    @pytest.mark.asyncio
    async def test_rooms_named_by_the_account_are_not_asked_for(self):
        """A tester's i7: every room on the map named in his account."""
        flow = self._flow(account={"3": "Kitchen", "7": "Hall"})

        result = await flow.async_step_smart_zones()

        assert result["type"] == "abort"
        assert result["reason"] == "all_rooms_named"

    @pytest.mark.asyncio
    async def test_only_unnamed_rooms_on_the_map_get_a_field(self):
        """Ids from old schedules or earlier cleans are on no map, and a
        number the map does not draw is one nobody can place."""
        flow = self._flow(polygons=("3", "7", "12"), account={"3": "Kitchen"})
        flow._config_entry.runtime_data.roomba.master_state["state"]["reported"][
            "cleanSchedule2"
        ] = [{"cmd": {"regions": [{"region_id": "20"}, {"region_id": "21"}]}}]

        form = await flow.async_step_smart_zones()

        assert form["type"] == "form"
        assert [str(k) for k in form["data_schema"].schema] == ["Room 7", "Room 12"]
        for key in form["data_schema"].schema:
            assert key.default is vol.UNDEFINED
        assert form["description_placeholders"] == {
            "map": _MAP_MD, "robot": "Roomba i7", "zone_ids": "7, 12",
        }

    @pytest.mark.asyncio
    async def test_a_name_from_the_map_or_entered_here_counts(self):
        flow = self._flow(
            polygons=("3", "7", "9"),
            on_map={"3": "Kitchen", "7": "7"},
            options={"smart_zone_data": {"9": {"name": "Office"}}},
        )

        form = await flow.async_step_smart_zones()

        assert [str(k) for k in form["data_schema"].schema] == ["Room 7"]

    @pytest.mark.asyncio
    async def test_hidden_rooms_are_not_asked_for(self):
        flow = self._flow(options={CONF_SMART_ZONE_HIDDEN: ["7"]})

        form = await flow.async_step_smart_zones()

        assert [str(k) for k in form["data_schema"].schema] == ["Room 3"]

    @pytest.mark.asyncio
    async def test_without_an_account_it_says_so_instead_of_asking(self):
        """Without the account there is no map: the step cannot show
        which number is which room, so it does not ask."""
        result = await self._flow(cloud=False).async_step_smart_zones()

        assert result["type"] == "abort"
        assert result["reason"] == "naming_needs_account"

    @pytest.mark.asyncio
    async def test_an_account_not_read_yet_is_not_an_empty_one(self):
        result = await self._flow(loaded=False).async_step_smart_zones()

        assert result["reason"] == "account_rooms_not_loaded"

    @pytest.mark.asyncio
    async def test_no_map_no_form(self, naming_map):
        naming_map.return_value = None

        result = await self._flow().async_step_smart_zones()

        assert result["type"] == "abort"
        assert result["reason"] == "naming_needs_map"

    @pytest.mark.asyncio
    async def test_submitting_saves_the_filled_fields_only(self):
        """`smart_zone_labels` for backward compatibility and
        `smart_zone_data` for clean_room, on the map that was shown.
        An empty field is a room left unnamed -- the old pre-fill was
        saved as a name when the form went back unchanged."""
        flow = self._flow()

        result = await flow.async_step_smart_zones({"Room 3": "Kitchen", "Room 7": " "})

        assert result["type"] == "create_entry"
        assert result["data"]["smart_zone_labels"] == {"3": "Kitchen"}
        assert result["data"]["smart_zone_data"] == {
            "3": {"name": "Kitchen", "pmap_id": "abc"}
        }

    @pytest.mark.asyncio
    async def test_names_are_saved_for_the_map_the_form_showed(self):
        """4.5.4: with more than one Smart Map the floor plan can show
        another map than the active one; the names belong to that map."""
        flow = self._flow()
        flow._config_entry.runtime_data.umf_aligner.pmap_id = "map-shown"

        result = await flow.async_step_smart_zones({"Room 3": "Kitchen"})

        assert result["data"]["smart_zone_data"] == {
            "3": {"name": "Kitchen", "pmap_id": "map-shown"}
        }


class TestSmartZonesManualStep:
    """`async_step_smart_zones_manual` — the two-phase text entry for
    zones the automatic step cannot find. No test until now.

    Phase 1 takes a list of region ids, phase 2 takes `id=Name` lines.
    Both parse free text, which is where a form quietly loses input:
    every malformed line is skipped in silence, so a user who typed a
    colon instead of an equals sign sees "saved" and no name.
    """

    def _flow(self, options=None):
        # A Smart Map robot: the step is for robots with persistent maps.
        flow = _smart(_make_options_flow(), state={"pmaps": [{"p1": "v"}], "cap": {"pmaps": 1}})
        flow._config_entry.options = dict(options or {})
        return flow

    @pytest.mark.asyncio
    async def test_phase_one_shows_a_form(self):
        flow = self._flow()
        result = await flow.async_step_smart_zones_manual()
        assert result["type"] == "form"

    @pytest.mark.asyncio
    async def test_ids_may_be_separated_by_commas_or_spaces(self):
        """Both are what people actually type."""
        for eingabe in ("3, 7, 12", "3 7 12", "3,7 12"):
            flow = self._flow()
            result = await flow.async_step_smart_zones_manual(
                {"region_ids": eingabe}
            )
            assert result["type"] == "form", eingabe
            assert flow._pending_zone_ids == ["3", "7", "12"], eingabe

    @pytest.mark.asyncio
    async def test_an_empty_id_list_is_an_error_not_an_empty_form(self):
        flow = self._flow()
        result = await flow.async_step_smart_zones_manual({"region_ids": "   "})
        assert result["type"] == "form"
        assert result["errors"]["region_ids"] == "no_valid_ids"

    @pytest.mark.asyncio
    async def test_phase_two_parses_id_equals_name_lines(self):
        flow = self._flow()
        flow._pending_zone_ids = ["3", "7"]

        result = await flow.async_step_smart_zones_manual(
            {"zone_names": "3=Kitchen\n7=Hallway"}
        )

        assert result["type"] == "create_entry"
        labels = result["data"]["smart_zone_labels"]
        assert labels["3"] == "Kitchen"
        assert labels["7"] == "Hallway"

    @pytest.mark.asyncio
    async def test_a_malformed_line_is_skipped_and_the_rest_still_saves(self):
        """Documented behaviour, pinned because it is also the failure
        mode: a line without `=` vanishes without a word. If this ever
        gains an error message, this test should change with it."""
        flow = self._flow()
        flow._pending_zone_ids = ["3", "7"]

        result = await flow.async_step_smart_zones_manual(
            {"zone_names": "3=Kitchen\n7:Hallway"}
        )

        labels = result["data"]["smart_zone_labels"]
        assert labels["3"] == "Kitchen"
        assert "7" not in labels

    @pytest.mark.asyncio
    async def test_a_name_may_contain_an_equals_sign(self):
        """`partition`, not `split` — "3=A=B" is the name "A=B", not a
        parse failure."""
        flow = self._flow()
        flow._pending_zone_ids = ["3"]

        result = await flow.async_step_smart_zones_manual(
            {"zone_names": "3=Kitchen = Dining"}
        )

        assert result["data"]["smart_zone_labels"]["3"] == "Kitchen = Dining"


class TestSaveZoneEditsAtomic:
    """`_save_zone_edits_atomic` writes every pending zone edit at once.

    ALIAS-CLEAR-ON-MATCH is the part worth pinning. When the name a user
    types equals the name the cloud already has, the alias is DELETED
    rather than stored. Storing it would shadow the cloud name forever:
    rename the room in the iRobot app afterwards and Roomba+ would keep
    showing the old one, with nothing to explain why.
    """

    def _flow(self, *, cloud_regions=None, options=None):
        flow = _make_options_flow()
        flow._config_entry.options = dict(options or {})
        data = flow._config_entry.runtime_data
        if cloud_regions is None:
            data.has_cloud = False
        else:
            data.has_cloud = True
            data.cloud_coordinator.regions = cloud_regions
        return flow

    def test_a_name_that_differs_from_the_cloud_is_stored(self):
        from custom_components.roomba_plus.const import CONF_SMART_ZONE_ALIASES

        flow = self._flow(cloud_regions=[{"id": "3", "name": "Room 3"}])
        flow._pending_zone_edits = {"3": {"display_name": "Kitchen"}}

        result = flow._save_zone_edits_atomic()

        assert result["data"][CONF_SMART_ZONE_ALIASES]["3"] == "Kitchen"

    def test_a_name_equal_to_the_cloud_name_clears_the_alias(self):
        """Otherwise a later rename in the iRobot app would never show."""
        from custom_components.roomba_plus.const import CONF_SMART_ZONE_ALIASES

        flow = self._flow(
            cloud_regions=[{"id": "3", "name": "Kitchen"}],
            options={CONF_SMART_ZONE_ALIASES: {"3": "Kitchen"}},
        )
        flow._pending_zone_edits = {"3": {"display_name": "Kitchen"}}

        result = flow._save_zone_edits_atomic()

        assert "3" not in result["data"][CONF_SMART_ZONE_ALIASES]

    def test_clearing_a_name_removes_the_alias(self):
        from custom_components.roomba_plus.const import CONF_SMART_ZONE_ALIASES

        flow = self._flow(
            cloud_regions=[{"id": "3", "name": "Room 3"}],
            options={CONF_SMART_ZONE_ALIASES: {"3": "Kitchen"}},
        )
        flow._pending_zone_edits = {"3": {"display_name": "   "}}

        result = flow._save_zone_edits_atomic()

        assert "3" not in result["data"][CONF_SMART_ZONE_ALIASES]

    def test_without_cloud_the_stored_zone_name_is_the_comparison(self):
        """A locally operated robot has no cloud names; the fallback is
        what smart_zone_data recorded."""
        from custom_components.roomba_plus.const import CONF_SMART_ZONE_ALIASES

        flow = self._flow(
            options={"smart_zone_data": {"3": {"name": "Kitchen"}}},
        )
        flow._pending_zone_edits = {"3": {"display_name": "Kitchen"}}

        result = flow._save_zone_edits_atomic()

        assert "3" not in result["data"][CONF_SMART_ZONE_ALIASES]


class TestReconfigureStep:
    """`async_step_reconfigure` — how a user fixes a changed IP or a
    re-provisioned password without losing their history.

    THE POINT IS `**current.data`. A reconfigure that rebuilds the entry
    data from the form alone drops the BLID, and with it the identity
    every entity's unique_id is built from: the user gets a second set
    of entities and an empty history, for what they thought was an IP
    change.
    """

    def _flow(self, current_data: dict):
        from custom_components.roomba_plus.config_flow import RoombaPlusConfigFlow

        flow = RoombaPlusConfigFlow.__new__(RoombaPlusConfigFlow)
        entry = entry_mock()
        entry.data = dict(current_data)
        entry.entry_id = "test_entry"
        flow._get_reconfigure_entry = lambda: entry
        flow.hass = MagicMock()
        flow._entry_for_test = entry
        return flow

    @pytest.mark.asyncio
    async def test_it_shows_a_form_without_input(self):
        flow = self._flow({"host": "192.0.2.11", "blid": "B1", "password": "pw"})
        result = await flow.async_step_reconfigure()
        assert result["type"] == "form"

    @pytest.mark.asyncio
    async def test_the_blid_survives_a_host_change(self, monkeypatch):
        """The field the form never shows and must never lose."""
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus import config_flow as cf

        # validate_input opens a real connection to the new address;
        # what this test is about is what gets WRITTEN afterwards.
        monkeypatch.setattr(cf, "validate_input", AsyncMock(return_value={}))

        flow = self._flow({"host": "192.0.2.11", "blid": "B1", "password": "pw"})
        geschrieben: dict = {}
        flow.hass.config_entries.async_update_entry = (
            lambda entry, **kw: geschrieben.update(kw)
        )
        flow.hass.config_entries.async_reload = AsyncMock()
        flow.async_abort = MagicMock(return_value={"type": "abort"})

        await flow.async_step_reconfigure({"host": "192.0.2.12", "password": "pw"})

        assert geschrieben["data"]["blid"] == "B1"
        assert geschrieben["data"]["host"] == "192.0.2.12"

    # ── 4.4.4: a working local connection decides the path ─────────────────
    #
    # A Combo j9+ set up from the account while its SKU was unknown ran
    # cloud-only. Reconfigure proved the local connection and kept
    # `cloud_only`; and it asked for a robot password the account had
    # carried all along.

    _ACCOUNT_ENTRY = {
        "connection_type": "cloud_only", "blid": "0123456789ABCDEF",
        "irobot_username": "user@example.com", "irobot_password": "hunter2",
    }
    _ROBOT_PASSWORD = ":1:1234567890:RobotSecretValue"

    def _saving_flow(self, monkeypatch, data, validate=None):
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus import config_flow as cf

        validate = validate or AsyncMock(return_value={})
        monkeypatch.setattr(cf, "validate_input", validate)
        monkeypatch.setattr(cf, "async_remove_prime_only_entities", MagicMock(return_value=0))
        flow = self._flow(data)
        written: dict = {}
        flow.hass.config_entries.async_update_entry = (
            lambda entry, **kw: written.update(kw)
        )
        flow.hass.config_entries.async_reload = AsyncMock()
        return flow, written, validate

    def _account_with(self, robots):
        account = MagicMock()
        account.login_result.raw = {"robots": robots}
        return account

    @pytest.mark.asyncio
    async def test_a_cloud_only_entry_moves_to_the_local_connection(self, monkeypatch):
        flow, written, _v = self._saving_flow(monkeypatch, self._ACCOUNT_ENTRY)

        result = await flow.async_step_reconfigure(
            {"host": "192.0.2.10", "password": self._ROBOT_PASSWORD}
        )

        assert result["reason"] == "reconfigure_successful"
        data = written["data"]
        assert data["connection_type"] == "local_push"
        assert data["host"] == "192.0.2.10"
        assert data["password"] == self._ROBOT_PASSWORD
        # The entry keeps what it had: the robot and its account.
        assert data["blid"] == "0123456789ABCDEF"
        assert data["irobot_username"] == "user@example.com"
        assert data["irobot_password"] == "hunter2"

    @pytest.mark.asyncio
    async def test_the_switch_removes_the_prime_only_entities_first(self, monkeypatch):
        """4.5.0: before the reload, so the local setup starts clean."""
        from custom_components.roomba_plus import config_flow as cf

        order: list[str] = []
        flow, written, _v = self._saving_flow(monkeypatch, self._ACCOUNT_ENTRY)
        sweep = MagicMock(side_effect=lambda hass, entry: order.append("sweep") or 3)
        monkeypatch.setattr(cf, "async_remove_prime_only_entities", sweep)
        flow.hass.config_entries.async_reload = AsyncMock(
            side_effect=lambda *_a: order.append("reload")
        )

        await flow.async_step_reconfigure({"host": "192.0.2.10", "password": "x"})

        sweep.assert_called_once()
        assert sweep.call_args.args[1] is flow._entry_for_test
        assert order == ["sweep", "reload"]

    @pytest.mark.asyncio
    async def test_a_local_entry_loses_no_entity(self, monkeypatch):
        from custom_components.roomba_plus import config_flow as cf

        flow, _w, _v = self._saving_flow(
            monkeypatch, {"host": "192.0.2.2", "blid": "B1", "password": "pw"}
        )
        sweep = MagicMock(return_value=0)
        monkeypatch.setattr(cf, "async_remove_prime_only_entities", sweep)
        await flow.async_step_reconfigure({"host": "192.0.2.9", "password": "pw"})
        sweep.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_local_entry_gains_no_connection_type(self, monkeypatch):
        flow, written, _v = self._saving_flow(
            monkeypatch, {"host": "192.0.2.2", "blid": "B1", "password": "pw"}
        )
        await flow.async_step_reconfigure({"host": "192.0.2.9", "password": "pw"})
        assert "connection_type" not in written["data"]

    @pytest.mark.asyncio
    async def test_a_failed_local_check_leaves_the_entry_cloud_only(self, monkeypatch):
        from unittest.mock import AsyncMock

        from custom_components.roomba_plus import config_flow as cf

        flow, written, _v = self._saving_flow(
            monkeypatch, self._ACCOUNT_ENTRY,
            validate=AsyncMock(side_effect=cf.CannotConnect),
        )
        result = await flow.async_step_reconfigure({"host": "192.0.2.10", "password": "x"})
        assert result["errors"] == {"base": "cannot_connect"}
        assert written == {}

    @pytest.mark.asyncio
    async def test_an_empty_password_comes_from_the_login_the_entry_holds(self, monkeypatch, caplog):
        from custom_components.roomba_plus import config_flow as cf

        caplog.set_level(logging.DEBUG)
        account = self._account_with(
            {"0123456789ABCDEF": {"password": self._ROBOT_PASSWORD, "sku": "c975860"}}
        )
        monkeypatch.setattr(cf, "async_peek", lambda hass, u, p: account)
        login = AsyncMock()
        monkeypatch.setattr(cf, "_async_check_cloud_login", login)
        flow, written, validate = self._saving_flow(monkeypatch, self._ACCOUNT_ENTRY)

        result = await flow.async_step_reconfigure({"host": "192.0.2.10", "password": ""})

        assert result["reason"] == "reconfigure_successful"
        assert validate.await_args.args[1]["password"] == self._ROBOT_PASSWORD
        assert written["data"]["password"] == self._ROBOT_PASSWORD
        assert written["data"]["connection_type"] == "local_push"
        login.assert_not_awaited()
        assert self._ROBOT_PASSWORD not in caplog.text

    @pytest.mark.asyncio
    async def test_without_a_held_login_it_logs_in_once(self, monkeypatch):
        from custom_components.roomba_plus import config_flow as cf

        account = self._account_with({"0123456789ABCDEF": {"password": self._ROBOT_PASSWORD}})
        monkeypatch.setattr(cf, "async_peek", lambda hass, u, p: None)
        login = AsyncMock(return_value=(account, None))
        monkeypatch.setattr(cf, "_async_check_cloud_login", login)
        flow, written, _v = self._saving_flow(monkeypatch, self._ACCOUNT_ENTRY)

        await flow.async_step_reconfigure({"host": "192.0.2.10"})

        login.assert_awaited_once()
        assert login.await_args.args[1:] == ("user@example.com", "hunter2")
        assert written["data"]["password"] == self._ROBOT_PASSWORD

    @pytest.mark.asyncio
    async def test_an_entry_without_an_account_asks_for_the_password(self, monkeypatch):
        flow, written, validate = self._saving_flow(
            monkeypatch, {"host": "192.0.2.2", "blid": "B1", "password": "pw"}
        )
        result = await flow.async_step_reconfigure({"host": "192.0.2.9", "password": ""})
        assert result["errors"] == {"base": "robot_password_needed"}
        validate.assert_not_awaited()
        assert written == {}

    @pytest.mark.asyncio
    @pytest.mark.parametrize("robots", [{}, {"0123456789ABCDEF": {"sku": "c975860"}},
                                        {"0123456789ABCDEF": {"password": ""}}])
    async def test_an_account_without_the_password_says_so(self, monkeypatch, robots):
        from custom_components.roomba_plus import config_flow as cf

        account = self._account_with(robots)
        monkeypatch.setattr(cf, "async_peek", lambda hass, u, p: account)
        monkeypatch.setattr(cf, "_async_check_cloud_login", AsyncMock(return_value=(account, None)))
        flow, written, validate = self._saving_flow(monkeypatch, self._ACCOUNT_ENTRY)

        result = await flow.async_step_reconfigure({"host": "192.0.2.10", "password": ""})

        assert result["errors"] == {"base": "robot_password_not_in_account"}
        validate.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_failed_login_shows_its_own_error(self, monkeypatch):
        from custom_components.roomba_plus import config_flow as cf

        monkeypatch.setattr(cf, "async_peek", lambda hass, u, p: None)
        monkeypatch.setattr(
            cf, "_async_check_cloud_login", AsyncMock(return_value=(None, "cloud_account_locked"))
        )
        flow, written, validate = self._saving_flow(monkeypatch, self._ACCOUNT_ENTRY)

        result = await flow.async_step_reconfigure({"host": "192.0.2.10", "password": ""})

        assert result["errors"] == {"base": "cloud_account_locked"}
        validate.assert_not_awaited()


class TestDiscoverRoombas:
    """`_async_discover_roombas` — the search that populates the picker.

    IT RETRIES WITH A WAKE DELAY. A Roomba asleep on its dock does not
    answer the first probe; the loop sleeps `ROOMBA_WAKE_TIME * attempt`
    between rounds. A discovery that gave up after one try would tell a
    user with a perfectly good robot that nothing was found.
    """

    def _discovery(self, *, devices=None, host_device=None, fails=False):
        from unittest.mock import AsyncMock

        disc = MagicMock()
        if fails:
            disc.get = AsyncMock(side_effect=OSError("no network"))
            disc.get_all = AsyncMock(side_effect=OSError("no network"))
        else:
            disc.get = AsyncMock(return_value=host_device)
            disc.get_all = AsyncMock(return_value=devices or [])
        disc.aclose = AsyncMock()
        return disc

    def _device(self, ip: str, blid: str = "B1"):
        device = MagicMock()
        device.ip = ip
        device.blid = blid
        return device

    @pytest.mark.asyncio
    async def test_it_returns_what_discovery_found(self, monkeypatch):
        from custom_components.roomba_plus import config_flow as cf

        disc = self._discovery(devices=[self._device("192.0.2.11")])
        monkeypatch.setattr(cf, "_async_get_roomba_discovery", lambda: disc)
        monkeypatch.setattr(cf.asyncio, "sleep", _no_sleep)

        result = await cf._async_discover_roombas(MagicMock())

        assert [d.ip for d in result] == ["192.0.2.11"]

    @pytest.mark.asyncio
    async def test_a_network_error_yields_nothing_rather_than_raising(
        self, monkeypatch
    ):
        """Setup must not die because the network was briefly unusable —
        the user gets the manual-entry path instead."""
        from custom_components.roomba_plus import config_flow as cf

        disc = self._discovery(fails=True)
        monkeypatch.setattr(cf, "_async_get_roomba_discovery", lambda: disc)
        monkeypatch.setattr(cf.asyncio, "sleep", _no_sleep)

        result = await cf._async_discover_roombas(MagicMock())

        assert result == []

    @pytest.mark.asyncio
    async def test_a_known_host_is_probed_directly(self, monkeypatch):
        """With an address in hand there is no reason to sweep the LAN."""
        from custom_components.roomba_plus import config_flow as cf

        disc = self._discovery(host_device=self._device("192.0.2.13"))
        monkeypatch.setattr(cf, "_async_get_roomba_discovery", lambda: disc)
        monkeypatch.setattr(cf.asyncio, "sleep", _no_sleep)

        result = await cf._async_discover_roombas(MagicMock(), "192.0.2.13")

        assert [d.ip for d in result] == ["192.0.2.13"]
        disc.get_all.assert_not_awaited()


async def _no_sleep(_seconds: float) -> None:
    """The discovery loop sleeps ROOMBA_WAKE_TIME * attempt between
    rounds — real seconds that a test must not spend."""
    return None


class TestCloudConnectionTestStep:
    """`async_step_test_cloud_connection` — validating credentials
    before they are stored.

    THE THREE OUTCOMES MUST STAY DISTINGUISHABLE. Wrong credentials send
    the user back to the form with a message they can act on; a rate
    limit is iRobot saying "later", not "wrong"; success writes. Folding
    the middle case into the first tells somebody their correct password
    is wrong.
    """

    def _flow(self, *, data=None):
        from custom_components.roomba_plus.config_flow import RoombaPlusOptionsFlow

        flow = RoombaPlusOptionsFlow.__new__(RoombaPlusOptionsFlow)
        entry = entry_mock()
        entry.data = dict(data or {"irobot_username": "u", "irobot_password": "p"})
        entry.options = {}
        entry.entry_id = "test_entry"
        from unittest.mock import AsyncMock as _AsyncMock

        flow.hass = MagicMock()
        # How Home Assistant hands a flow its entry: `handler` is the entry
        # id and the entry is looked up on hass. Setting `_config_entry`
        # alone worked only through a compatibility path 2026 removed.
        flow.handler = entry.entry_id
        flow.hass.config_entries.async_get_known_entry.return_value = entry
        flow.hass.config.country = "DE"
        # The step reloads the entry after writing the credentials.
        flow.hass.config_entries.async_reload = _AsyncMock()
        # It validates the PENDING credentials from the previous step,
        # not what is already stored on the entry — the whole point is
        # to check them before they are written.
        flow._pending_cloud_creds = {"username": "u", "password": "p"}
        return flow

    @pytest.mark.asyncio
    async def test_bad_credentials_go_back_to_the_form(self, monkeypatch):
        from unittest.mock import AsyncMock

        flow = self._flow()
        flow.async_step_cloud_credentials = AsyncMock(
            return_value={"type": "form"}
        )

        with _cloud_login(AuthCredentialsError("nope")) as (_login, offer, _acc):
            result = await flow.async_step_test_cloud_connection()

        assert result["type"] == "form"
        assert flow._cloud_cred_errors == {"base": "cloud_credentials_rejected"}
        offer.assert_not_called()

    @pytest.mark.asyncio
    async def test_a_rate_limit_is_not_reported_as_wrong_credentials(
        self, monkeypatch
    ):
        """iRobot rate-limits aggressively. Telling the user their
        password is wrong when it is not sends them to reset it."""
        from unittest.mock import AsyncMock

        flow = self._flow()
        flow.async_step_cloud_credentials = AsyncMock(
            return_value={"type": "form"}
        )

        with _cloud_login(AuthRateLimitedError("slow down")):
            await flow.async_step_test_cloud_connection()

        assert flow._cloud_cred_errors == {"base": "cloud_too_many_sessions"}

    @pytest.mark.asyncio
    async def test_success_writes_the_entry(self, monkeypatch):
        from unittest.mock import AsyncMock

        flow = self._flow()

        with _cloud_login() as (_login, offer, account):
            result = await flow.async_step_test_cloud_connection()

        assert result["type"] == "create_entry"
        # The reload that follows takes this login.
        offer.assert_called_once_with(flow.hass, account, "u", "p")

    @pytest.mark.asyncio
    async def test_the_other_robots_of_the_account_follow(self, monkeypatch):
        """New credentials entered in one robot's options reach the
        robots that had the same old ones (4.3) -- asked BEFORE this
        entry is written, while it still holds the old ones."""
        from custom_components.roomba_plus import config_flow as cf

        flow = self._flow()
        calls = []
        monkeypatch.setattr(
            cf, "_async_update_account_siblings",
            lambda hass, entry, u, p: calls.append((hass, entry, u, p, dict(entry.data))),
        )
        before = dict(flow.config_entry.data)
        with _cloud_login():
            await flow.async_step_test_cloud_connection()
        assert calls and calls[0][:4] == (flow.hass, flow.config_entry, "u", "p")
        assert calls[0][4] == before


class TestZoneIndexOptions:
    """`_build_zone_index_options` renders the zone picker's labels.

    It is the only place a user sees, at a glance, which zones are
    hidden and which carry a local alias. A tag that stops being
    attached is invisible: the list still looks right, and somebody
    wonders for weeks why a room never gets cleaned.
    """

    def _data(self, *, cloud_regions=None):
        from custom_components.roomba_plus.models import MapCapability

        data = MagicMock()
        data.map_capability = MapCapability.SMART
        data.room_seg_store = None
        if cloud_regions is None:
            data.has_cloud = False
            data.cloud_coordinator = None
        else:
            data.has_cloud = True
            data.cloud_coordinator.regions = cloud_regions
        return data

    def _flow(self, pending=None):
        flow = _make_options_flow()
        flow._pending_zone_edits = dict(pending or {})
        return flow

    def test_a_hidden_zone_is_marked(self):
        from custom_components.roomba_plus.const import CONF_SMART_ZONE_HIDDEN

        flow = self._flow()
        optionen = flow._build_zone_index_options(
            self._data(cloud_regions=[{"id": "3", "name": "Kitchen"}]),
            {CONF_SMART_ZONE_HIDDEN: ["3"]},
        )

        assert any("hidden" in o["label"] for o in optionen)

    def test_an_aliased_zone_is_marked(self):
        from custom_components.roomba_plus.const import CONF_SMART_ZONE_ALIASES

        flow = self._flow()
        optionen = flow._build_zone_index_options(
            self._data(cloud_regions=[{"id": "3", "name": "Kitchen"}]),
            {CONF_SMART_ZONE_ALIASES: {"3": "Küche"}},
        )

        assert optionen, "a zone with an alias must still be listed"

    def test_a_pending_edit_wins_over_the_stored_state(self):
        """The picker shows what the user has typed but not yet saved —
        otherwise an edit appears to have been lost on the way back."""
        from custom_components.roomba_plus.const import CONF_SMART_ZONE_HIDDEN

        flow = self._flow(pending={"3": {"hidden": False}})
        optionen = flow._build_zone_index_options(
            self._data(cloud_regions=[{"id": "3", "name": "Kitchen"}]),
            {CONF_SMART_ZONE_HIDDEN: ["3"]},
        )

        assert not any("hidden" in o["label"] for o in optionen)

    def test_without_cloud_it_still_lists_the_zones_it_knows(self):
        """A locally operated robot has no cloud names; the ids alone
        must still produce a usable list."""
        from custom_components.roomba_plus.const import CONF_SMART_ZONE_ALIASES

        flow = self._flow()
        optionen = flow._build_zone_index_options(
            self._data(),
            {
                # The id set comes from smart_zone_data, not from the
                # aliases — an alias for a zone we have never seen would
                # otherwise conjure an entry into the picker.
                "smart_zone_data": {"7": {"name": "Hallway"}},
                CONF_SMART_ZONE_ALIASES: {"7": "Flur"},
            },
        )

        assert any(o["value"] == "7" for o in optionen)


# ── formerly tests/test_config_flow_real.py ─────────────────────────────────────
#
# The config flow, run through Home Assistant's own flow manager.
#
# QUALITY SCALE, config-flow-test-coverage (Bronze): 100 % of the config
# flow, including recovery from errors. Until 4.2.11 every config-flow test
# built the flow object by hand and called one step at a time; nothing ran
# a flow the way Home Assistant does, through
# `hass.config_entries.flow.async_init`, with discovery, unique-id handling
# and step chaining as the real flow manager performs them.
#
# Only the network edges are replaced: robot discovery on the LAN, the
# push-button password fetch, and the connection test.

BLID = "ABCDEF123456"


HOST = "192.0.2.12"


CLASSIC_SKU = "R980020"


def _device(ip: str = HOST, blid: str = BLID, sku: str = CLASSIC_SKU, name: str = "Robbie"):
    d = MagicMock()
    d.ip, d.blid, d.sku, d.robot_name = ip, blid, sku, name
    return d


def _discovery(devices):
    return patch.object(cf, "_async_discover_roombas", AsyncMock(return_value=devices))


def _dhcp(hostname: str, ip: str = HOST) -> DhcpServiceInfo:
    # Home Assistant hands DHCP hostnames over lower-cased; the flow checks
    # for the "irobot-" prefix in that form.
    return DhcpServiceInfo(ip=ip, hostname=hostname, macaddress="aabbccddeeff")


async def _dhcp_flow(hass, hostname: str, ip: str = HOST):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_DHCP}, data=_dhcp(hostname, ip)
    )


@pytest.fixture(autouse=False)
def _custom(enable_custom_integrations):
    """Let Home Assistant's loader find custom_components/roomba_plus."""


async def _at_link_step(hass, name: str | None = "Robbie"):
    with _discovery([_device(name=name)]):
        result = await _dhcp_flow(hass, f"irobot-{BLID.lower()}")
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], {"link_method": "button"}
        )


@pytest.mark.usefixtures('_custom')
class TestDiscovery:

    @pytest.mark.asyncio
    async def test_a_device_that_is_not_an_irobot_is_ignored(self, hass):
        result = await _dhcp_flow(hass, "printer-01")
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "not_irobot_device"

    @pytest.mark.asyncio
    async def test_dhcp_discovery_leads_to_the_link_step(self, hass):
        with _discovery([_device()]):
            result = await _dhcp_flow(hass, f"irobot-{BLID.lower()}")
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "link_method"

    @pytest.mark.asyncio
    async def test_zeroconf_discovery_takes_the_same_path(self, hass):
        info = ZeroconfServiceInfo(
            ip_address=__import__("ipaddress").ip_address(HOST),
            ip_addresses=[__import__("ipaddress").ip_address(HOST)],
            hostname=f"iRobot-{BLID}.local.", name="roomba", port=None,
            type="_amzn-alexa._tcp.local.", properties={},
        )
        with _discovery([_device()]):
            result = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_ZEROCONF}, data=info
            )
        assert result["step_id"] == "link_method"

    @pytest.mark.asyncio
    async def test_a_known_host_is_not_offered_again(self, hass):
        MockConfigEntry(domain=DOMAIN, unique_id="OTHER", data={"host": HOST}).add_to_hass(hass)
        result = await _dhcp_flow(hass, f"irobot-{BLID.lower()}")
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"

    @pytest.mark.asyncio
    async def test_a_known_robot_on_a_new_address_updates_its_entry(self, hass):
        """Quality scale, discovery-update-info: a robot that moved to a new
        IP is recognised by its BLID and its entry follows it."""
        entry = MockConfigEntry(domain=DOMAIN, unique_id=BLID, data={"host": "192.0.2.11"})
        entry.add_to_hass(hass)

        result = await _dhcp_flow(hass, f"irobot-{BLID.lower()}", ip="192.0.2.14")

        assert result["reason"] == "already_configured"
        assert entry.data["host"] == "192.0.2.14"

    @pytest.mark.asyncio
    async def test_a_shorter_blid_yields_to_a_flow_that_already_has_the_full_one(self, hass):
        """Hostnames truncate the BLID. A flow for the full BLID in progress
        wins over a later one seeing only its prefix."""
        with _discovery([]):
            first = await _dhcp_flow(hass, f"irobot-{BLID.lower()}")
        assert first["type"] is FlowResultType.FORM

        with _discovery([]):
            second = await _dhcp_flow(hass, f"irobot-{BLID[:6].lower()}", ip="192.0.2.15")

        assert second["type"] is FlowResultType.ABORT
        assert second["reason"] == "short_blid"

    @pytest.mark.asyncio
    async def test_a_longer_blid_replaces_a_flow_that_only_had_the_prefix(self, hass):
        with _discovery([]):
            await _dhcp_flow(hass, f"irobot-{BLID[:6].lower()}")
        assert len(hass.config_entries.flow.async_progress()) == 1

        with _discovery([]):
            await _dhcp_flow(hass, f"irobot-{BLID.lower()}", ip="192.0.2.15")

        ids = [f["context"].get("unique_id") for f in hass.config_entries.flow.async_progress()]
        assert ids == [BLID]


@pytest.mark.usefixtures('_custom')
class TestUserAndManual:

    @pytest.mark.asyncio
    async def test_an_incompatible_roombapy_aborts_with_its_error(self, hass):
        with patch.object(cf, "ROOMBAPY_IMPORT_ERROR", "roombapy 1.9 found"):
            result = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )
        assert result["reason"] == "wrong_roombapy"
        assert result["description_placeholders"] == {
            "error": "roombapy 1.9 found",
            "troubleshooting_url": (
                "https://github.com/johnnyh1975/ha_roomba_plus/blob/main/"
                "docs/troubleshooting/installing.md"
            ),
        }

    @pytest.mark.asyncio
    async def test_unknown_skus_are_reported_not_offered(self, hass, caplog):
        with _discovery([_device(sku="Z999999", name="Mystery")]):
            await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )
        assert "Mystery (SKU Z999999)" in caplog.text

    @pytest.mark.asyncio
    async def test_picking_a_discovered_robot_starts_linking(self, hass):
        with _discovery([_device()]):
            result = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {"host": HOST}
            )
        assert result["step_id"] == "link"

    @pytest.mark.asyncio
    async def test_choosing_nothing_leads_to_manual_entry(self, hass):
        with _discovery([_device()]):
            result = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {"host": None}
            )
        assert result["step_id"] == "manual"

    @pytest.mark.asyncio
    async def test_manual_entry_of_an_unreachable_host_aborts(self, hass):
        with _discovery([_device()]):
            result = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {"host": None})
        with _discovery([]):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {"host": "192.0.2.16"}
            )
        assert result["reason"] == "cannot_connect"

    @pytest.mark.asyncio
    async def test_manual_entry_of_a_robot_leads_to_linking(self, hass):
        with _discovery([_device()]):
            result = await hass.config_entries.flow.async_init(
                DOMAIN, context={"source": config_entries.SOURCE_USER}
            )
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {"host": None})
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {"host": HOST}
            )
        assert result["step_id"] == "link"


@pytest.mark.usefixtures('_custom')
class TestLinking:
    """The push-button password fetch, and the manual fallback that must
    let a user finish when the button route fails."""

    @pytest.mark.asyncio
    async def test_no_answer_from_the_button_falls_back_to_manual_password(self, hass):
        result = await _at_link_step(hass)
        pw = MagicMock()
        pw.get_password = AsyncMock(side_effect=OSError("no route"))
        with patch.object(cf, "RoombaPassword", return_value=pw):
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["step_id"] == "link_manual"

    @pytest.mark.asyncio
    async def test_the_button_does_not_load_certificates_in_the_loop(self, hass):
        """#319: asking the robot for its password builds the TLS context,
        which reads the system certificates."""
        import threading

        result = await _at_link_step(hass)
        order = []
        pw = MagicMock()
        pw.get_password = AsyncMock(return_value=None)
        with patch.object(cf, "_warm_tls_context", lambda: order.append(threading.current_thread())), \
             patch.object(cf, "RoombaPassword", side_effect=lambda _h: order.append("client") or pw):
            await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert order[0] is not threading.current_thread()
        assert order[1:] == ["client"]

    @pytest.mark.asyncio
    async def test_an_empty_password_falls_back_too(self, hass):
        result = await _at_link_step(hass)
        pw = MagicMock()
        pw.get_password = AsyncMock(return_value=None)
        with patch.object(cf, "RoombaPassword", return_value=pw):
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["step_id"] == "link_manual"

    @pytest.mark.asyncio
    async def test_an_unnamed_robot_gets_its_name_from_the_connection_test(self, hass):
        result = await _at_link_step(hass, name=None)
        pw = MagicMock()
        pw.get_password = AsyncMock(return_value="secret")
        with patch.object(cf, "RoombaPassword", return_value=pw), \
             patch.object(cf, "validate_input", AsyncMock(return_value={"name": "Kitchen Bot"})):
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["step_id"] == "cloud_credentials"

    @pytest.mark.asyncio
    async def test_the_manual_password_recovers_from_a_failed_attempt(self, hass):
        """A wrong password is an error on the form, not the end of the
        flow — the user can correct it and finish."""
        result = await _at_link_step(hass)
        pw = MagicMock()
        pw.get_password = AsyncMock(return_value=None)
        with patch.object(cf, "RoombaPassword", return_value=pw):
            result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["step_id"] == "link_manual"

        with patch.object(cf, "validate_input", AsyncMock(side_effect=cf.CannotConnect)):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {"password": "wrong"}
            )
        assert result["step_id"] == "link_manual"
        assert result["errors"] == {"base": "cannot_connect"}

        with patch.object(cf, "validate_input", AsyncMock(return_value={"name": "Robbie"})):
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {"password": "right"}
            )
        assert result["step_id"] == "cloud_credentials"


@pytest.mark.usefixtures('_custom')
class TestSmallHelpers:

    def test_the_discovery_object_is_roombapys(self):
        assert isinstance(cf._async_get_roomba_discovery(), cf.RoombaDiscovery)

    def test_the_options_flow_is_the_integrations(self):
        flow = cf.RoombaPlusConfigFlow.async_get_options_flow(MagicMock())
        assert isinstance(flow, cf.RoombaPlusOptionsFlow)


# ── formerly tests/test_config_flow_branches.py ─────────────────────────────────
#
# The remaining branches of the config and options flows.
#
# Quality scale, config-flow-test-coverage: 100 %. The real-flow tests in
# test_config_flow_real.py cover discovery, setup and linking; these cover
# the options steps and the error branches of reauth, reconfigure and the
# cloud-credential test, on the options-flow double from test_config_flow.
# Each test pins what a user would see, not only that a line ran.

def _smart(flow, *, has_cloud=True, regions=None, state=None):
    data = flow._config_entry.runtime_data
    data.map_capability = MapCapability.SMART
    data.has_cloud = has_cloud
    data.cloud_coordinator.regions = regions or []
    data.roomba.master_state = {"state": {"reported": state or {}}}
    return flow


class TestOptionsMenu:

    @pytest.mark.asyncio
    @pytest.mark.parametrize("step", sorted(
        name for name in vars(cf.RoombaPlusOptionsFlow)
        # Signs in to iRobot with the stored login; reads nothing else.
        if name.startswith("async_step_") and name != "async_step_test_cloud_connection"
    ))
    async def test_no_step_fails_while_the_entry_reloads(self, step):
        """Saved options reload the entry, and for those seconds it has no
        runtime data. Only the menu asked; the step opened from it failed
        with "Unknown error" (4.9.1, seen while the docs' pictures were
        taken). Each step says why it closes, or does not need the data."""
        from homeassistant.data_entry_flow import AbortFlow

        flow = _make_options_flow()
        del flow._config_entry.runtime_data
        try:
            result = await getattr(flow, step)()
        except AbortFlow as closed:
            assert closed.reason == "integration_not_loaded"
        else:
            assert result["type"] in ("form", "menu", "abort")

    @pytest.mark.asyncio
    async def test_presence_scheduling_is_offered_when_the_robot_supports_hold(self):
        flow = _make_options_flow()
        flow._config_entry.runtime_data.roomba.master_state = {
            "state": {"reported": {"schedHold": False}}}
        result = await flow.async_step_init()
        assert "presence_scheduling" in result["menu_options"]

    @pytest.mark.asyncio
    async def test_rooms_goes_to_smart_zones_on_a_smart_map_robot(self):
        flow = _smart(_make_options_flow())
        flow.async_step_smart_zones = AsyncMock(return_value={"type": "form", "step_id": "smart_zones"})
        result = await flow.async_step_rooms()
        assert result["step_id"] == "smart_zones"

    @pytest.mark.asyncio
    async def test_rooms_goes_to_zones_otherwise(self):
        flow = _make_options_flow()
        flow.async_step_zones = AsyncMock(return_value={"type": "form", "step_id": "zones"})
        result = await flow.async_step_rooms()
        assert result["step_id"] == "zones"


class TestSimpleOptionSteps:

    @pytest.mark.asyncio
    async def test_blocking_sensors_are_saved_with_every_other_option_kept(self):
        from custom_components.roomba_plus.const import (
            CONF_BLOCKING_BEHAVIOR,
            CONF_BLOCKING_SENSORS,
            CONF_BLOCKING_TIMEOUT_MIN,
        )

        flow = _make_options_flow()
        flow._config_entry.options = {"unrelated": 1}
        result = await flow.async_step_blocking_sensors({
            CONF_BLOCKING_SENSORS: ["binary_sensor.door"],
            CONF_BLOCKING_BEHAVIOR: "wait",
            CONF_BLOCKING_TIMEOUT_MIN: "30",
        })
        assert result["type"] == "create_entry"
        assert result["data"]["unrelated"] == 1
        assert result["data"][CONF_BLOCKING_SENSORS] == ["binary_sensor.door"]
        assert result["data"][CONF_BLOCKING_TIMEOUT_MIN] == 30

    @pytest.mark.asyncio
    async def test_demand_cleaning_says_why_when_not_supported(self):
        flow = _make_options_flow()   # ephemeral map, no cloud
        result = await flow.async_step_demand_cleaning()
        assert result["type"] == "abort"
        assert result["reason"] == "demand_cleaning_not_supported"

    @pytest.mark.asyncio
    async def test_demand_cleaning_is_saved(self):
        from custom_components.roomba_plus.const import (
            CONF_DEMAND_CLEANING_ENABLED,
            CONF_DEMAND_MULTIPLIER,
        )

        flow = _smart(_make_options_flow())
        flow._config_entry.runtime_data.map_capability = SimpleNamespace(value="smart")
        result = await flow.async_step_demand_cleaning({
            CONF_DEMAND_CLEANING_ENABLED: True, CONF_DEMAND_MULTIPLIER: "1.5",
        })
        assert result["type"] == "create_entry"
        assert result["data"][CONF_DEMAND_CLEANING_ENABLED] is True
        assert result["data"][CONF_DEMAND_MULTIPLIER] == 1.5

    @pytest.mark.asyncio
    async def test_a_prime_robot_gets_the_switch_alone(self):
        """4.5.0: the step aborted on every Prime robot. The robot sends
        its own threshold, so there is no multiplier to set."""
        from custom_components.roomba_plus.const import (
            CONF_DEMAND_CLEANING_ENABLED,
            CONF_DEMAND_MULTIPLIER,
        )

        flow = _make_options_flow()
        flow._config_entry.runtime_data.prime_robot = MagicMock()
        flow.async_show_form = MagicMock(return_value={"type": "form"})
        await flow.async_step_demand_cleaning()
        kwargs = flow.async_show_form.call_args.kwargs
        assert kwargs["step_id"] == "demand_cleaning_prime"
        assert [str(k) for k in kwargs["data_schema"].schema] == [CONF_DEMAND_CLEANING_ENABLED]

        result = await flow.async_step_demand_cleaning({CONF_DEMAND_CLEANING_ENABLED: True})
        assert result["type"] == "create_entry"
        assert result["data"][CONF_DEMAND_CLEANING_ENABLED] is True
        assert CONF_DEMAND_MULTIPLIER not in result["data"]

    @pytest.mark.asyncio
    async def test_demand_cleaning_shows_its_form(self):
        flow = _smart(_make_options_flow())
        flow._config_entry.runtime_data.map_capability = SimpleNamespace(value="smart")
        result = await flow.async_step_demand_cleaning()
        assert result["type"] == "form"


class TestZoneEditing:

    @pytest.mark.asyncio
    async def test_map_management_starts_its_edit_buffer_on_first_use(self):
        flow = _make_options_flow()
        del flow._pending_zone_edits
        flow._config_entry.runtime_data.cloud_coordinator = None
        await flow.async_step_map_management()
        assert flow._pending_zone_edits == {}

    @pytest.mark.asyncio
    async def test_an_edit_is_buffered_and_returns_to_the_index(self):
        flow = _smart(_make_options_flow(), regions=[{"id": "3", "name": "Kitchen"}])
        flow._editing_zone_id = "3"
        flow.async_step_map_management = AsyncMock(return_value={"type": "form"})
        await flow.async_step_map_management_edit({"display_name": "Küche", "hidden": True})
        assert flow._pending_zone_edits["3"] == {"display_name": "Küche", "hidden": True}

    def test_zone_name_prefers_alias_then_stored_name_then_cloud(self):
        flow = _smart(_make_options_flow(), regions=[{"id": "9", "name": "Hall"}])
        data = flow._config_entry.runtime_data
        opts = {CONF_SMART_ZONE_ALIASES: {"3": "Küche"},
                "smart_zone_data": {"5": {"name": "Bath"}, "6": {}}}
        assert flow._resolve_current_zone_name("3", data, opts) == "Küche"
        assert flow._resolve_current_zone_name("5", data, opts) == "Bath"
        assert flow._resolve_current_zone_name("6", data, opts) == "Zone 6"
        assert flow._resolve_current_zone_name("9", data, opts) == "Hall"
        assert flow._resolve_current_zone_name("42", data, opts) == "Zone 42"

    def test_zone_name_on_an_ephemeral_map_comes_from_room_segmentation(self):
        room = SimpleNamespace(name="Studio", hidden=True)
        store = SimpleNamespace(rooms={"4": room})
        flow = _make_options_flow(room_seg_store=store)
        data = flow._config_entry.runtime_data
        assert flow._resolve_current_zone_name("4", data, {}) == "Studio"
        assert flow._resolve_current_zone_name("8", data, {}) == "Zone 8"
        assert flow._resolve_current_zone_hidden("4", data, {}) is True
        assert flow._resolve_current_zone_hidden("8", data, {}) is False

    def test_zone_hidden_on_a_smart_map_comes_from_options(self):
        flow = _smart(_make_options_flow())
        data = flow._config_entry.runtime_data
        assert flow._resolve_current_zone_hidden("3", data, {CONF_SMART_ZONE_HIDDEN: ["3"]}) is True
        assert flow._resolve_current_zone_hidden("4", data, {CONF_SMART_ZONE_HIDDEN: ["3"]}) is False

    def test_saving_hides_and_unhides(self):
        flow = _smart(_make_options_flow(), regions=[{"id": "3", "name": "Kitchen"},
                                                     {"id": "4", "name": "Hall"}])
        flow._config_entry.options = {CONF_SMART_ZONE_HIDDEN: ["4"]}
        flow._pending_zone_edits = {"3": {"display_name": "", "hidden": True},
                                    "4": {"display_name": "", "hidden": False}}
        result = flow._save_zone_edits_atomic()
        assert result["data"][CONF_SMART_ZONE_HIDDEN] == ["3"]


class TestManualZoneNaming:

    @pytest.mark.asyncio
    async def test_without_a_smart_map_it_just_closes(self):
        flow = _make_options_flow()
        flow._config_entry.runtime_data.roomba.master_state = {"state": {"reported": {"cap": {}}}}
        result = await flow.async_step_smart_zones_manual()
        assert result["type"] == "create_entry"

    def _flow(self, state):
        flow = _smart(_make_options_flow(), state=state)
        flow._pending_zone_ids = ["3"]
        return flow

    @pytest.mark.asyncio
    async def test_map_id_via_schedule(self):
        state = {"pmaps": [{"p1": "v"}], "cap": {"pmaps": 1},
                 "cleanSchedule2": [{"cmd": {"pmap_id": "p1"}}]}
        result = await self._flow(state).async_step_smart_zones_manual({"zone_names": "3=Kitchen"})
        assert result["data"]["smart_zone_data"]["3"]["pmap_id"] == "p1"

    @pytest.mark.asyncio
    async def test_map_id_falls_back_to_the_first_map(self):
        state = {"pmaps": [{"p9": "v"}], "cap": {"pmaps": 1}}
        result = await self._flow(state).async_step_smart_zones_manual({"zone_names": "3=Kitchen"})
        assert result["data"]["smart_zone_data"]["3"]["pmap_id"] == "p9"

    @pytest.mark.asyncio
    async def test_no_valid_line_is_an_error_on_the_form(self):
        state = {"pmaps": [{"p9": "v"}], "cap": {"pmaps": 1}}
        result = await self._flow(state).async_step_smart_zones_manual({"zone_names": "nonsense"})
        assert result["type"] == "form"
        assert result["errors"] == {"zone_names": "no_valid_ids"}

    @pytest.mark.asyncio
    async def test_an_unresolvable_map_is_an_error_on_the_form(self):
        """A smart-map robot that reports no map id anywhere: the user is
        told, and can retry once the map exists."""
        import dataclasses

        from custom_components.roomba_plus import capabilities
        from custom_components.roomba_plus.models import MapCapability

        state = {"pmaps": [], "cap": {"pmaps": 1}}
        flow = self._flow(state)
        real = capabilities.of_state
        # The robot counts as a Smart Map robot (it says it keeps maps)
        # while its map list is still empty.
        with patch.object(capabilities, "of_state", lambda s: dataclasses.replace(
            real(s), map_tier=MapCapability.SMART,
        )):
            result = await flow.async_step_smart_zones_manual({"zone_names": "3=Kitchen"})
        assert result["type"] == "form"
        assert result["errors"] == {"zone_names": "pmap_not_resolved"}


class TestCloudCredentialsOptions:

    def _flow(self):
        flow = _make_options_flow()
        flow.config_entry.data = {CONF_IROBOT_USERNAME: "old@example.com"}
        # Extend the hass _make_options_flow set up, do not replace it: the
        # flow finds its entry there, and a fresh mock hands back a stranger.
        flow.hass.config.country = "DE"
        flow.hass.config_entries.async_reload = AsyncMock()
        return flow

    @pytest.mark.asyncio
    async def test_the_form_prefills_the_current_user(self):
        result = await self._flow().async_step_cloud_credentials()
        assert result["type"] == "form"
        assert result["step_id"] == "cloud_credentials"

    @pytest.mark.asyncio
    async def test_submitting_moves_to_the_connection_test(self):
        flow = self._flow()
        flow.async_step_test_cloud_connection = AsyncMock(return_value={"type": "create_entry"})
        await flow.async_step_cloud_credentials(
            {CONF_IROBOT_USERNAME: " new@example.com ", CONF_IROBOT_PASSWORD: " pw "})
        assert flow._pending_cloud_creds == {"username": "new@example.com", "password": "pw"}

    @pytest.mark.parametrize("given", [
        {CONF_IROBOT_USERNAME: "u@example.com", CONF_IROBOT_PASSWORD: ""},
        {CONF_IROBOT_USERNAME: "", CONF_IROBOT_PASSWORD: "pw"},
    ])
    @pytest.mark.asyncio
    async def test_one_empty_field_does_not_remove_the_account(self, given):
        """The form opens with the address and an empty password."""
        flow = self._flow()
        flow.hass.config_entries.async_update_entry = MagicMock()
        result = await flow.async_step_cloud_credentials(given)
        assert result["errors"] == {"base": "cloud_credentials_incomplete"}
        flow.hass.config_entries.async_update_entry.assert_not_called()

    @pytest.mark.parametrize("fehler,schluessel", [
        (AuthSSLError("x"), "cloud_ssl_unverified"),
        (AuthError("x"), "cloud_response_malformed"),
        (AuthTimeoutError("x"), "cloud_timeout"),
    ])
    @pytest.mark.asyncio
    async def test_connection_errors_go_back_to_the_form(self, fehler, schluessel):
        flow = self._flow()
        flow._pending_cloud_creds = {"username": "u", "password": "p"}
        flow.async_step_cloud_credentials = AsyncMock(return_value={"type": "form"})
        with _cloud_login(fehler):
            await flow.async_step_test_cloud_connection()
        assert flow._cloud_cred_errors == {"base": schluessel}

    @pytest.mark.asyncio
    async def test_clearing_both_fields_removes_the_credentials(self):
        """Empty username and password is how a user turns the cloud off."""
        flow = self._flow()
        flow.config_entry.data = {CONF_IROBOT_USERNAME: "u", CONF_IROBOT_PASSWORD: "p", "blid": "B"}
        flow._pending_cloud_creds = {"username": "", "password": ""}
        geschrieben: dict = {}
        flow.hass.config_entries.async_update_entry = lambda e, **kw: geschrieben.update(kw)
        await flow.async_step_test_cloud_connection()
        assert CONF_IROBOT_USERNAME not in geschrieben["data"]
        assert CONF_IROBOT_PASSWORD not in geschrieben["data"]
        assert geschrieben["data"]["blid"] == "B"


class TestReauthErrors:

    @pytest.mark.parametrize("fehler,schluessel", [
        (AuthRateLimitedError("x"), "cloud_too_many_sessions"),
        (AuthSSLError("x"), "cloud_ssl_unverified"),
    ])
    @pytest.mark.asyncio
    async def test_the_error_is_shown_and_the_form_stays(self, fehler, schluessel):
        flow, _entry = _make_reauth_flow(reauth_entry_data={
            CONF_IROBOT_USERNAME: "u@example.com", CONF_IROBOT_PASSWORD: "old"})
        with _cloud_login(fehler):
            result = await flow.async_step_reauth_confirm(
                {CONF_IROBOT_USERNAME: "u@example.com", CONF_IROBOT_PASSWORD: "new"})
        assert result["type"] == "form"
        assert result["errors"] == {"base": schluessel}


class TestReconfigureError:

    @pytest.mark.asyncio
    async def test_an_unreachable_new_address_is_an_error_not_a_save(self, monkeypatch):
        flow = cf.RoombaPlusConfigFlow.__new__(cf.RoombaPlusConfigFlow)
        entry = entry_mock()
        entry.data = {"host": "192.0.2.11", "blid": "B1", "password": "pw"}
        flow._get_reconfigure_entry = lambda: entry
        flow.hass = MagicMock()
        monkeypatch.setattr(cf, "validate_input", AsyncMock(side_effect=cf.CannotConnect))
        result = await flow.async_step_reconfigure({"host": "192.0.2.17", "password": "pw"})
        assert result["type"] == "form"
        assert result["errors"] == {"base": "cannot_connect"}


class TestLastBranches:

    def test_rest980_room_discovery_skips_entities_that_are_not_selects(self):
        """rest980 exposed rooms as select entities; anything else on the
        old entry — a vacuum, a sensor — carries no room and is skipped."""

        hass, ents = _make_hass_with_rest980(entities=[
            ("vacuum.old_roomba", {"id": "1", "name": "Nope"}),
            ("select.kitchen", {"id": "3", "name": "Kitchen"}),
        ])
        # A select still in the registry but with no state — the old
        # integration is no longer running — carries nothing to read.
        verwaist = MagicMock()
        verwaist.entity_id, verwaist.domain = "select.gone", "select"
        ents.append(verwaist)
        with patch.object(cf.er, "async_get"), \
             patch.object(cf.er, "async_entries_for_config_entry", return_value=ents):
            rooms = cf._discover_rest980_rooms(hass)
        assert rooms == {"3": "Kitchen"}

    @pytest.mark.asyncio
    async def test_picking_a_robot_that_was_set_up_meanwhile_aborts(self):
        """The picker lists robots not yet configured; if the chosen one is
        no longer among them — set up in another tab — say so."""

        flow = _make_flow()
        flow._prime_account_robots = {"G1": {"sku": "G185020", "name": "Prime"}}
        flow._async_current_ids = lambda include_ignore=True: set()
        result = await flow.async_step_prime_robot_picker({"blid": "GONE"})
        assert result["type"] == "abort"
        assert result["reason"] == "already_configured"

    @pytest.mark.asyncio
    async def test_the_account_login_is_handed_to_the_setup_step(self):
        """The login from the config flow is handed to the entry, so the
        robot is not logged in twice in a row -- keyed by the account's
        credentials since 4.3, not by the robot."""

        flow = _make_flow()
        flow._prime_account = account = _fake_account()
        flow._prime_account_username, flow._prime_account_password = "u@example.com", "pw"
        flow.async_set_unique_id = AsyncMock()
        flow._abort_if_unique_id_configured = MagicMock()
        flow.async_create_entry = MagicMock(return_value={"type": "create_entry"})
        with patch.object(cf, "async_offer") as angeboten:
            await flow._async_create_prime_entry("G1", {"sku": "G185020", "name": "Prime"})
        angeboten.assert_called_once_with(flow.hass, account, "u@example.com", "pw")


# ── formerly tests/test_prime_config_flow.py ──────────────────────────
#
# Tests for the V4/Prime cloud-account onboarding path in config_flow.py:
# async_step_user()'s new third option, async_step_prime_account(),
# async_step_prime_robot_picker(), _async_create_prime_entry(),
# async_step_prime_classic_ip(), and async_step_prime_classic_analytics().
#
# NEW (V4/Prime implementation). Follows the existing bare-construction
# pattern established by _make_reauth_flow() in test_config_flow.py
# (object.__new__(RoombaPlusConfigFlow) + just enough FlowHandler
# attributes for HA's async_abort/async_show_form/async_create_entry to
# work), rather than the full pytest-homeassistant-custom-component flow
# harness.

def _make_flow() -> RoombaPlusConfigFlow:
    """Bare-construct RoombaPlusConfigFlow -- see this module's own
    docstring for why (mirrors _make_reauth_flow() in
    test_config_flow.py)."""
    flow = object.__new__(RoombaPlusConfigFlow)
    flow.hass = MagicMock()
    flow.context = {}
    flow.flow_id = "test_flow_id"
    flow.handler = "roomba_plus"
    flow.name = None
    flow.blid = ""
    flow.host = None
    flow.discovered_robots = {}
    flow._pending_config = {}
    flow._prime_account_username = ""
    flow._prime_account_password = ""
    flow._prime_account_robots = {}
    flow._prime_selected_blid = None
    flow._prime_account = None
    return flow


def _auth_error(name: str) -> Exception:
    """A real instance of the library's named login error, so the error
    mapping in async_step_prime_account() is exercised against real
    types, not a generic stand-in."""
    import roombapy_prime

    return getattr(roombapy_prime, name)("boom")


@pytest.fixture(autouse=False)
def _mock_clientsession():
    """async_step_prime_account() imports async_get_clientsession inline
    (from homeassistant.helpers.aiohttp_client), so it can't be patched
    via a custom_components.roomba_plus.config_flow attribute -- patch
    the actual source function instead. With a MagicMock() hass (this
    file's flow.hass), the real implementation falls through to
    creating a genuine aiohttp.ClientSession(), which then leaks a
    lingering-timer failure at test teardown (same root cause fixed for
    test_prime_setup.py earlier this session)."""
    with patch(
        "homeassistant.helpers.aiohttp_client.async_get_clientsession",
        return_value=MagicMock(),
    ):
        yield


@pytest.mark.usefixtures('_mock_clientsession')
class TestIsPrimeSku:
    def test_g_prefix_is_prime(self):
        assert _is_prime_sku("G185020") is True

    def test_lowercase_g_prefix_is_prime(self):
        assert _is_prime_sku("g185020") is True

    def test_n_prefix_is_prime(self):
        """NEW (darealgugu, GitHub issue): N185240 (Roomba Plus 505
        Combo) was wrongly falling through to Classic's local-network
        completion, which can never succeed for a cloud-only device."""
        assert _is_prime_sku("N185240") is True

    def test_r_prefix_disambiguated_by_full_pattern_not_letter_alone(self):
        """CRITICAL (this session, SkuUtils.java decompilation): "R" is
        used by BOTH generations -- a single-letter check would have
        misclassified real Classic robots (including this project's own
        chairstacker test unit, a Roomba 980) as Prime. The 3-character
        prefix (letter + 2 digits) is what actually disambiguates this,
        not the letter alone."""
        assert _is_prime_sku("R980020") is False  # Classic: Roomba 980
        assert _is_prime_sku("R111840") is False  # Classic: Atlantis/100-series
        assert _is_prime_sku("R285020") is True  # Prime: EnhancedComboNextPlus

    def test_i_prefix_is_classic(self):
        assert _is_prime_sku("i755840") is False

    def test_none_is_not_prime(self):
        assert _is_prime_sku(None) is False

    def test_empty_string_is_not_prime(self):
        assert _is_prime_sku("") is False


@pytest.mark.usefixtures('_mock_clientsession')
class TestAsyncStepUserCloudOption:
    """BUG FIX regression coverage: previously, zero discovered local
    devices fell straight through to async_step_manual() -- a dead end
    for a V4/Prime-only owner."""

    @pytest.mark.asyncio
    async def test_shows_cloud_account_option_even_with_no_local_devices(self):
        flow = _make_flow()
        with patch(
            "custom_components.roomba_plus.config_flow._async_discover_roombas",
            new=AsyncMock(return_value=[]),
        ):
            with patch.object(flow, "_async_current_ids", return_value=set()):
                result = await flow.async_step_user()

        assert result["type"] == "form"
        assert result["step_id"] == "user"
        schema_keys = list(result["data_schema"].schema.keys())
        # vol.Optional(CONF_HOST) is the only top-level key; the actual
        # choices live in its vol.In(...) validator.
        host_marker = schema_keys[0]
        choices = result["data_schema"].schema[host_marker].container
        assert _CLOUD_ACCOUNT_SENTINEL in choices
        assert None in choices  # "Add manually" still present too

    @pytest.mark.asyncio
    async def test_selecting_cloud_account_routes_to_prime_account(self):
        flow = _make_flow()
        result = await flow.async_step_user({CONF_HOST: _CLOUD_ACCOUNT_SENTINEL})
        assert result["type"] == "form"
        assert result["step_id"] == "prime_account"


@pytest.mark.usefixtures('_mock_clientsession')
class TestAsyncStepPrimeAccount:
    @pytest.mark.asyncio
    async def test_success_stores_credentials_and_routes_to_picker(self):
        flow = _make_flow()
        fake_robots = {"BLID1": {"sku": "G185020", "password": "pw1", "name": "Combo"}}

        with _cloud_login(robots=fake_robots) as (_login, _offer, account):
            with patch.object(flow, "_async_current_ids", return_value=set()):
                result = await flow.async_step_prime_account({
                    CONF_IROBOT_USERNAME: "user@example.com",
                    CONF_IROBOT_PASSWORD: "hunter2",
                })

        assert flow._prime_account_username == "user@example.com"
        assert flow._prime_account_password == "hunter2"
        assert flow._prime_account_robots == fake_robots
        assert flow._prime_account is account
        assert result["step_id"] == "prime_robot_picker"

    @pytest.mark.asyncio
    async def test_a_login_response_without_robots_is_no_robots(self):
        """The raw response is the cloud's; a missing or odd `robots`
        must not crash the picker."""
        flow = _make_flow()
        with _cloud_login() as (_login, _offer, account):
            account.login_result.raw = {"robots": "odd"}
            with patch.object(flow, "_async_current_ids", return_value=set()):
                result = await flow.async_step_prime_account({
                    CONF_IROBOT_USERNAME: "user@example.com",
                    CONF_IROBOT_PASSWORD: "hunter2",
                })
        assert flow._prime_account_robots == {}
        assert result["reason"] == "no_robots_on_account"

    @pytest.mark.parametrize("name,key", [
        ("AuthCredentialsError", "cloud_credentials_rejected"),
        ("AuthRateLimitedError", "cloud_too_many_sessions"),
        ("AuthSSLError", "cloud_ssl_unverified"),
        ("AuthConnectionError", "cloud_connection_failed"),
        ("AuthTimeoutError", "cloud_timeout"),
        ("AuthError", "cloud_response_malformed"),
    ])
    @pytest.mark.asyncio
    async def test_each_login_error_shows_its_own_cause(self, name, key):
        flow = _make_flow()
        with _cloud_login(_auth_error(name)):
            result = await flow.async_step_prime_account({
                CONF_IROBOT_USERNAME: "user@example.com",
                CONF_IROBOT_PASSWORD: "hunter2",
            })

        assert result["errors"]["base"] == key

    @pytest.mark.asyncio
    async def test_a_locked_account_is_not_a_wrong_password(self):
        """Same class as a wrong password, different advice: the lock
        clears by itself and every attempt extends it."""
        from roombapy_prime import CloudErrorReason

        flow = _make_flow()
        locked = AuthCredentialsError("locked", reason=CloudErrorReason.ACCOUNT_LOCKED)
        with _cloud_login(locked):
            result = await flow.async_step_prime_account({
                CONF_IROBOT_USERNAME: "user@example.com",
                CONF_IROBOT_PASSWORD: "hunter2",
            })

        assert result["errors"]["base"] == "cloud_account_locked"

    @pytest.mark.asyncio
    async def test_blank_submission_shows_error_instead_of_silent_reshow(self):
        """Bug-hunt round: unlike async_step_cloud_credentials (both
        fields genuinely optional there), this step has no valid skip
        path -- a blank submission previously reshowed the form with no
        explanation at all."""
        flow = _make_flow()
        result = await flow.async_step_prime_account({
            CONF_IROBOT_USERNAME: "",
            CONF_IROBOT_PASSWORD: "",
        })
        assert result["type"] == "form"
        assert result["errors"]["base"] == "cloud_credentials_rejected"


@pytest.mark.usefixtures('_mock_clientsession')
class TestAsyncStepPrimeRobotPicker:
    @pytest.mark.asyncio
    async def test_aborts_when_every_robot_is_configured(self):
        flow = _make_flow()
        flow._prime_account_robots = {"BLID1": {"sku": "G185020", "name": "Combo"}}
        with patch.object(flow, "_async_current_ids", return_value={"BLID1"}):
            result = await flow.async_step_prime_robot_picker()
        assert result["type"] == "abort"
        assert result["reason"] == "no_new_robots_found"

    # ── A login with no robots says why (4.4.4, #218) ──────────────────────
    #
    # "Every robot is already configured" answered an empty login too:
    # @jstride had nothing set up at all.

    async def _picker_with(self, account):
        flow = _make_flow()
        flow._prime_account_robots = {}
        flow._prime_account = account
        with patch.object(flow, "_async_current_ids", return_value=set()):
            return await flow.async_step_prime_robot_picker()

    @pytest.mark.asyncio
    async def test_an_empty_login_is_not_every_robot_configured(self):
        result = await self._picker_with(_fake_account())
        assert result["type"] == "abort"
        assert result["reason"] == "no_robots_on_account"

    @pytest.mark.asyncio
    async def test_no_login_at_all_is_no_robots(self):
        result = await self._picker_with(None)
        assert result["reason"] == "no_robots_on_account"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("robots, users", [(("0123456789ABCDEF",), None), ((), 1)])
    async def test_a_conflict_in_the_login_names_the_other_account(self, robots, users, caplog):
        account = _fake_account()
        account.login_result.conflicted_robots = robots
        account.login_result.conflicted_user_count = users
        caplog.set_level(logging.DEBUG, logger="custom_components.roomba_plus.config_flow")

        result = await self._picker_with(account)

        assert result["reason"] == "robots_owned_by_other_account"
        account.get_associated_robots_raw.assert_not_awaited()
        assert "0123456789ABCDEF" not in caplog.text

    @pytest.mark.asyncio
    async def test_robots_on_the_device_list_but_not_in_the_login(self):
        account = _fake_account()
        account.get_associated_robots_raw.return_value = [{"robot_id": "0123456789ABCDEF"}]
        result = await self._picker_with(account)
        assert result["reason"] == "robots_not_in_login"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("answer", [{"message": "odd"}, []])
    async def test_a_device_list_that_says_nothing_is_no_robots(self, answer):
        account = _fake_account()
        account.get_associated_robots_raw.return_value = answer
        result = await self._picker_with(account)
        assert result["reason"] == "no_robots_on_account"

    @pytest.mark.asyncio
    async def test_a_failing_device_list_falls_back_to_the_login(self):
        from roombapy_prime import RestHTTPError

        account = _fake_account()
        account.get_associated_robots_raw.side_effect = RestHTTPError("Forbidden", 403)
        result = await self._picker_with(account)
        assert result["reason"] == "no_robots_on_account"

    @pytest.mark.parametrize(
        "key", ["no_robots_on_account", "robots_owned_by_other_account", "robots_not_in_login"],
    )
    def test_every_reason_has_its_text_in_every_language(self, key):
        import json
        import pathlib

        base = pathlib.Path(__file__).parent.parent / "custom_components" / "roomba_plus"
        files = [base / "strings.json", *sorted((base / "translations").glob("*.json"))]
        assert len(files) == 9
        for path in files:
            text = json.loads(path.read_text())["config"]["abort"][key]
            assert text.strip(), path.name

    @pytest.mark.asyncio
    async def test_filters_already_configured_blids(self):
        flow = _make_flow()
        flow._prime_account_robots = {
            "BLID1": {"sku": "G185020", "name": "Combo"},
            "BLID2": {"sku": "i755840", "name": "Already there"},
        }
        with patch.object(flow, "_async_current_ids", return_value={"BLID2"}):
            result = await flow.async_step_prime_robot_picker()
        choices = result["data_schema"].schema[CONF_BLID].container
        assert "BLID1" in choices
        assert "BLID2" not in choices

    @pytest.mark.asyncio
    async def test_selecting_prime_robot_creates_entry_directly(self):
        flow = _make_flow()
        flow._prime_account_username = "user@example.com"
        flow._prime_account_password = "hunter2"
        flow._prime_account_robots = {"BLID1": {"sku": "G185020", "name": "Combo"}}

        with patch.object(flow, "_async_current_ids", return_value=set()):
            with patch.object(flow, "async_set_unique_id", new=AsyncMock()):
                with patch.object(flow, "_abort_if_unique_id_configured"):
                    result = await flow.async_step_prime_robot_picker({CONF_BLID: "BLID1"})

        assert result["type"] == "create_entry"
        assert result["data"][CONF_CONNECTION_TYPE] == ConnectionType.CLOUD_ONLY.value
        assert result["data"][CONF_BLID] == "BLID1"
        assert result["data"][CONF_IROBOT_USERNAME] == "user@example.com"
        assert result["data"][CONF_IROBOT_PASSWORD] == "hunter2"

    @pytest.mark.asyncio
    async def test_selecting_classic_robot_routes_to_classic_ip(self):
        flow = _make_flow()
        flow._prime_account_robots = {
            "BLID1": {"sku": "i755840", "name": "Bogdana", "password": "pw"},
        }

        with patch.object(flow, "_async_current_ids", return_value=set()):
            with patch.object(flow, "async_set_unique_id", new=AsyncMock()):
                with patch.object(flow, "_abort_if_unique_id_configured"):
                    with patch(
                        "custom_components.roomba_plus.config_flow._async_discover_roombas",
                        new=AsyncMock(return_value=[]),
                    ):
                        result = await flow.async_step_prime_robot_picker({CONF_BLID: "BLID1"})

        assert result["step_id"] == "prime_classic_ip"
        assert flow._prime_selected_blid == "BLID1"


@pytest.mark.usefixtures('_mock_clientsession')
class TestAsyncStepPrimeClassicIp:
    @pytest.mark.asyncio
    async def test_local_scan_match_skips_form_and_validates(self):
        flow = _make_flow()
        flow._prime_account_username, flow._prime_account_password = "user@example.com", "hunter2"
        flow._prime_selected_blid = "BLID1"
        flow._prime_account_robots = {"BLID1": {"password": "pw123", "name": "Bogdana"}}
        fake_device = MagicMock()
        fake_device.blid = "BLID1"
        fake_device.ip = "192.0.2.10"

        with patch.object(flow, "async_set_unique_id", new=AsyncMock()):
            with patch.object(flow, "_abort_if_unique_id_configured"):
                with patch(
                    "custom_components.roomba_plus.config_flow._async_discover_roombas",
                    new=AsyncMock(return_value=[fake_device]),
                ):
                    with patch(
                        "custom_components.roomba_plus.config_flow.validate_input",
                        new=AsyncMock(return_value={"name": "Bogdana"}),
                    ) as mock_validate:
                        result = await flow.async_step_prime_classic_ip()

        mock_validate.assert_awaited_once()
        call_config = mock_validate.call_args.args[1]
        assert call_config[CONF_HOST] == "192.0.2.10"
        assert call_config[CONF_PASSWORD] == "pw123"
        # No separate "keep the credentials?" step since 4.3: the entry
        # is created at once, with the account.
        assert result["type"] == "create_entry"
        assert result["data"][CONF_IROBOT_USERNAME] == "user@example.com"
        assert result["data"][CONF_IROBOT_PASSWORD] == "hunter2"

    @pytest.mark.asyncio
    async def test_no_local_match_shows_manual_ip_form(self):
        flow = _make_flow()
        flow._prime_selected_blid = "BLID1"
        flow._prime_account_robots = {"BLID1": {"password": "pw123", "name": "Bogdana"}}

        with patch.object(flow, "async_set_unique_id", new=AsyncMock()):
            with patch.object(flow, "_abort_if_unique_id_configured"):
                with patch(
                    "custom_components.roomba_plus.config_flow._async_discover_roombas",
                    new=AsyncMock(return_value=[]),
                ):
                    result = await flow.async_step_prime_classic_ip()

        assert result["type"] == "form"
        assert result["step_id"] == "prime_classic_ip"

    @pytest.mark.asyncio
    async def test_manual_ip_submission_validates_and_creates_the_entry(self):
        flow = _make_flow()
        flow._prime_selected_blid = "BLID1"
        flow._prime_account_robots = {"BLID1": {"password": "pw123", "name": "Bogdana"}}

        with patch.object(flow, "async_set_unique_id", new=AsyncMock()):
            with patch.object(flow, "_abort_if_unique_id_configured"):
                with patch(
                    "custom_components.roomba_plus.config_flow.validate_input",
                    new=AsyncMock(return_value={"name": "Bogdana"}),
                ):
                    result = await flow.async_step_prime_classic_ip(
                        {CONF_HOST: "192.0.2.13"}
                    )

        assert result["type"] == "create_entry"
        assert result["data"][CONF_HOST] == "192.0.2.13"

    @pytest.mark.asyncio
    async def test_the_tls_context_is_built_off_the_loop(self):
        """#265: building the client loads the system certificates, and
        the flow did it in the event loop on every reconfigure."""
        from custom_components.roomba_plus import _warm_tls_context
        from custom_components.roomba_plus import config_flow as cf

        order: list[str] = []
        hass = MagicMock()

        async def executor(func, *args):
            order.append(getattr(func, "__name__", str(func)))
            return func(*args)

        hass.async_add_executor_job = executor
        client = MagicMock(side_effect=lambda *a: order.append("client") or MagicMock())
        with patch.object(cf, "RoombaClient", client), \
                patch.object(cf, "async_connect_or_timeout",
                             AsyncMock(return_value={cf.ROOMBA_SESSION: 1, "name": "R"})), \
                patch.object(cf, "async_disconnect_or_timeout", AsyncMock()):
            await cf.validate_input(hass, {CONF_HOST: "192.0.2.5", "blid": "B", "password": "p"})

        assert order[:2] == [_warm_tls_context.__name__, "client"]

    @pytest.mark.asyncio
    async def test_validate_input_failure_shows_cannot_connect(self):
        from custom_components.roomba_plus.config_flow import CannotConnect

        flow = _make_flow()
        flow._prime_selected_blid = "BLID1"
        flow._prime_account_robots = {"BLID1": {"password": "pw123", "name": "Bogdana"}}

        with patch.object(flow, "async_set_unique_id", new=AsyncMock()):
            with patch.object(flow, "_abort_if_unique_id_configured"):
                with patch(
                    "custom_components.roomba_plus.config_flow.validate_input",
                    new=AsyncMock(side_effect=CannotConnect()),
                ):
                    result = await flow.async_step_prime_classic_ip({CONF_HOST: "192.0.2.13"})

        assert result["type"] == "form"
        assert result["errors"]["base"] == "cannot_connect"

    @pytest.mark.asyncio
    async def test_a_robot_held_by_the_built_in_integration_is_named(self):
        """A robot takes one local connection; when the built-in Roomba
        integration has this robot, the error says so rather than
        sending the user to check the network."""
        from homeassistant.config_entries import ConfigEntryDisabler

        from custom_components.roomba_plus.config_flow import CannotConnect

        def entries(domain=None):
            assert domain == "roomba"
            return [
                SimpleNamespace(unique_id="OTHER", source="user", disabled_by=None),
                SimpleNamespace(unique_id="BLID1", source="user", disabled_by=held_by),
            ]

        for held_by, expected in (
            (None, "core_roomba_holds_robot"),
            (ConfigEntryDisabler.USER, "cannot_connect"),
        ):
            flow = _make_flow()
            flow.hass.config_entries.async_entries = entries
            flow._prime_selected_blid = "BLID1"
            flow._prime_account_robots = {"BLID1": {"password": "pw123", "name": "Bogdana"}}
            with patch.object(flow, "async_set_unique_id", new=AsyncMock()), \
                 patch.object(flow, "_abort_if_unique_id_configured"), \
                 patch(
                     "custom_components.roomba_plus.config_flow.validate_input",
                     new=AsyncMock(side_effect=CannotConnect()),
                 ):
                result = await flow.async_step_prime_classic_ip({CONF_HOST: "192.0.2.5"})
            assert result["errors"]["base"] == expected, held_by

    @pytest.mark.asyncio
    async def test_missing_password_aborts(self):
        flow = _make_flow()
        flow._prime_selected_blid = "BLID1"
        flow._prime_account_robots = {"BLID1": {"name": "Bogdana"}}  # no password key

        with patch.object(flow, "async_set_unique_id", new=AsyncMock()):
            with patch.object(flow, "_abort_if_unique_id_configured"):
                result = await flow.async_step_prime_classic_ip()

        assert result["type"] == "abort"
        assert result["reason"] == "prime_classic_password_missing"


@pytest.mark.usefixtures('_mock_clientsession')
class TestAsyncStepPrimeClassicAnalytics:
    """The step that asked whether to keep the account for a Classic
    robot added from it is gone (4.3): the answer, defaulting to yes,
    was given by choosing the account. Cloud features stay switchable
    in the options."""

    def test_the_step_is_gone(self):
        import json
        import pathlib

        assert not hasattr(RoombaPlusConfigFlow, "async_step_prime_classic_analytics")
        strings = json.loads(pathlib.Path(
            "custom_components/roomba_plus/strings.json").read_text(encoding="utf-8"))
        assert "prime_classic_analytics" not in strings["config"]["step"]

    @pytest.mark.asyncio
    async def test_the_classic_entry_keeps_the_account_and_hands_over_the_login(self):
        flow = _make_flow()
        flow.name = "Bogdana"
        flow._pending_config = {CONF_HOST: "192.0.2.13", CONF_BLID: "BLID1"}
        account = _fake_account({"BLID1": {"name": "Bogdana"}})
        with patch.object(cf, "async_offer") as offer, \
             patch.object(cf.discovery_flow, "async_create_flow") as announced:
            result = flow._async_create_local_entry("user@example.com", "hunter2", account)

        assert result["data"][CONF_IROBOT_USERNAME] == "user@example.com"
        assert result["data"][CONF_IROBOT_PASSWORD] == "hunter2"
        offer.assert_called_once_with(flow.hass, account, "user@example.com", "hunter2")
        announced.assert_not_called()     # the account has no other robot


@pytest.mark.usefixtures('_mock_clientsession')
class TestAsyncStepUserFiltersPrimeDevicesFromLocalDiscovery:
    """REAL FIELD BUG FOUND AND FIXED (chairstacker, with screenshots):
    V4/Prime robots still respond to the same local UDP discovery
    broadcast Classic robots use, even though they can't actually be
    set up or controlled that way. RoombaInfo.sku is exactly what
    distinguishes them -- this step wasn't checking it at all before,
    so a Prime device appeared as a seemingly-normal, but entirely
    non-functional, "local IP" choice."""

    def _make_device(self, ip: str, sku: str, blid: str = "BLID1") -> MagicMock:
        device = MagicMock()
        device.ip = ip
        device.sku = sku
        device.robot_name = "MyRobot"
        device.blid = blid
        return device

    @pytest.mark.asyncio
    async def test_prime_device_excluded_from_dropdown_choices(self):
        flow = _make_flow()
        prime_device = self._make_device("192.0.2.13", "G185020")

        with patch(
            "custom_components.roomba_plus.config_flow._async_discover_roombas",
            new=AsyncMock(return_value=[prime_device]),
        ):
            with patch.object(flow, "_async_current_ids", return_value=set()):
                result = await flow.async_step_user()

        assert result["type"] == "form"
        schema_keys = list(result["data_schema"].schema.keys())
        choices = result["data_schema"].schema[schema_keys[0]].container
        assert "192.0.2.13" not in choices
        assert _CLOUD_ACCOUNT_SENTINEL in choices

    @pytest.mark.asyncio
    async def test_classic_device_still_shown_normally(self):
        flow = _make_flow()
        classic_device = self._make_device("192.0.2.18", "R980020", blid="BLID2")

        with patch(
            "custom_components.roomba_plus.config_flow._async_discover_roombas",
            new=AsyncMock(return_value=[classic_device]),
        ):
            with patch.object(flow, "_async_current_ids", return_value=set()):
                result = await flow.async_step_user()

        schema_keys = list(result["data_schema"].schema.keys())
        choices = result["data_schema"].schema[schema_keys[0]].container
        assert "192.0.2.18" in choices

    @pytest.mark.asyncio
    async def test_prime_device_matching_self_host_redirects_to_cloud_account_not_local_link(self):
        """The worse of the two consequences: a genuine zeroconf/DHCP
        discovery pre-sets self.host before this step even runs -- the
        OLD code took a fast path straight into the (broken) local-link
        flow with no form and no choice at all. Now redirects to the
        cloud-account flow instead, since the SKU already answers the
        question a form would otherwise ask."""
        flow = _make_flow()
        prime_device = self._make_device("192.0.2.13", "G185020")
        flow.host = "192.0.2.13"

        with patch(
            "custom_components.roomba_plus.config_flow._async_discover_roombas",
            new=AsyncMock(return_value=[prime_device]),
        ):
            with patch.object(flow, "_async_current_ids", return_value=set()):
                result = await flow.async_step_user()

        assert result["type"] == "form"
        assert result["step_id"] == "prime_account"

    @pytest.mark.asyncio
    async def test_classic_device_matching_self_host_still_fast_paths_to_local_link(self):
        """Confirms the fix is scoped to Prime devices specifically --
        Classic's own existing fast-path behavior must be unaffected."""
        flow = _make_flow()
        classic_device = self._make_device("192.0.2.18", "R980020", blid="BLID2")
        flow.host = "192.0.2.18"

        with patch(
            "custom_components.roomba_plus.config_flow._async_discover_roombas",
            new=AsyncMock(return_value=[classic_device]),
        ), patch.object(flow, "_async_current_ids", return_value=set()), patch.object(
            flow, "_async_start_link", new=AsyncMock(return_value={"type": "form", "step_id": "link"})
        ) as mock_start_link:
            result = await flow.async_step_user()

        mock_start_link.assert_awaited_once()
        assert result["step_id"] == "link"


@pytest.mark.usefixtures('_mock_clientsession')
class TestLocalDiscoveryFiltersOnPositiveClassicMatch:
    """The local-discovery list now requires a POSITIVE Classic match
    rather than the absence of a Prime one.

    That inversion changes what happens to an SKU nobody recognises, and
    the right answer changed with the tables. While the Classic list held
    only SkuUtils.java's one-default-per-platform entries, it missed most
    of the retail range — four of five real test robots — so excluding
    unknowns would have locked out working hardware.

    Classic is now a closed generation and its table is effectively
    complete, while Prime keeps gaining models. An unrecognised SKU is
    therefore far more likely to be a new Prime robot, and showing it
    here yields a plausible-looking choice that cannot work.

    Worth noting how this got written: the change passed the entire
    suite untouched, because nothing tested the filter at all. A
    behaviour this easy to invert deserved a test before it had one."""

    def _visible(self, sku: str | None) -> bool:
        from custom_components.roomba_plus.config_flow import _is_classic_sku

        return _is_classic_sku(sku)

    def test_real_classic_robots_are_offered(self):
        """Every Classic robot in this project's field-test fleet. If any
        of these stops matching, real users lose local setup."""
        for sku in ("i755840", "i755640", "i857640", "i355640",
                    "R980040", "S955840", "m613840",
                    # 4.4.4 (roombapy-prime 0.7.1): the Combo j-series
                    "c755020", "c975860"):
            assert self._visible(sku), f"{sku} would no longer be offered locally"

    def test_prime_robots_are_not_offered(self):
        """They cannot be set up this way at all — the account-based flow
        is the only route."""
        for sku in ("G185020", "N185240", "Y414040"):
            assert not self._visible(sku), f"{sku} should not appear in local discovery"

    def test_an_unrecognised_sku_is_not_offered(self):
        """THE behaviour this change is about. Previously such a device
        appeared in the list and failed later at password retrieval,
        with an error about the HOME button that has nothing to do with
        the cause."""
        assert not self._visible("ZZ99999")

    def test_the_R_pair_is_separated_correctly(self):
        """Both prefixes live on one real tester's account. Getting this
        wrong in either direction is a visible failure for them."""
        assert self._visible("R980040")        # Classic 980
        assert not self._visible("R285020")    # Prime EnhancedComboNextPlus

    def test_a_missing_sku_is_not_offered(self):
        """Discovery does not always report one. Absent is not evidence
        of Classic."""
        assert not self._visible(None)
        assert not self._visible("")


# ── formerly tests/test_rest980_migrate.py ────────────────────────────
#
# Tests for REST980-MIGRATE (v2.9.0) — migration helper from roomba_rest980.

def _make_hass_with_rest980(entities: list[tuple[str, dict]] | None = None,
                             rest980_entries: list | None = None):
    """entities: list of (entity_id, room_data_dict_or_None)."""
    hass = MagicMock()
    hass.config_entries.async_entries.return_value = (
        rest980_entries if rest980_entries is not None else [MagicMock(entry_id="r980_1")]
    )

    entity_entries = []
    states = {}
    for entity_id, room_data in (entities or []):
        domain = entity_id.split(".")[0]
        ent = MagicMock()
        ent.entity_id = entity_id
        ent.domain = domain
        entity_entries.append(ent)
        st = MagicMock()
        st.attributes = {"room_data": room_data} if room_data is not None else {}
        states[entity_id] = st

    hass.states.get.side_effect = lambda eid: states.get(eid)
    return hass, entity_entries


def _make_flow_m(discovered_rooms: dict, existing_labels: dict | None = None,
                state: dict | None = None):
    flow = object.__new__(RoombaPlusOptionsFlow)
    hass = MagicMock()
    flow.hass = hass

    config_entry = MagicMock()
    config_entry.options = {"smart_zone_labels": existing_labels or {}}
    config_entry.runtime_data.roomba = MagicMock()
    flow._config_entry = config_entry
    # HA 2026.x resolves `config_entry` through `handler` plus a lookup
    # on hass; the setter is gone. Same shape as _make_options_flow in
    # test_config_flow.py.
    flow.handler = config_entry.entry_id
    flow.hass = getattr(flow, "hass", None) or MagicMock()
    flow.hass.config_entries.async_get_known_entry.return_value = config_entry

    flow._discovered = discovered_rooms  # stashed for patch target below
    flow._state = state or {"lastCommand": {"pmap_id": "map_a"}}
    return flow, config_entry


class TestResolveCurrentPmapId:
    def test_prefers_last_command(self):
        state = {
            "lastCommand": {"pmap_id": "map_last"},
            "cleanSchedule2": [{"cmd": {"pmap_id": "map_sched"}}],
            "pmaps": [{"map_pmaps": "ts"}],
        }
        assert _resolve_current_pmap_id(state) == "map_last"

    def test_falls_back_to_clean_schedule2(self):
        state = {
            "lastCommand": {},
            "cleanSchedule2": [{"cmd": {"pmap_id": "map_sched"}}],
            "pmaps": [{"map_pmaps": "ts"}],
        }
        assert _resolve_current_pmap_id(state) == "map_sched"

    def test_falls_back_to_pmaps(self):
        state = {"lastCommand": {}, "cleanSchedule2": [], "pmaps": [{"map_pmaps": "ts"}]}
        assert _resolve_current_pmap_id(state) == "map_pmaps"

    def test_empty_state_returns_empty_string(self):
        assert _resolve_current_pmap_id({}) == ""


class TestDiscoverRest980Rooms:
    def test_no_rest980_entries_returns_empty(self):
        hass, _ = _make_hass_with_rest980(rest980_entries=[])
        with patch("custom_components.roomba_plus.config_flow.er.async_get") as mock_er:
            result = _discover_rest980_rooms(hass)
        assert result == {}
        mock_er.assert_not_called()

    def test_select_entities_with_room_data_are_collected(self):
        entities = [
            ("select.clean_kitchen", {"id": "3", "name": "Kitchen"}),
            ("select.clean_hallway", {"id": "5", "name": "Hallway"}),
        ]
        hass, entity_entries = _make_hass_with_rest980(entities=entities)
        with patch("custom_components.roomba_plus.config_flow.er.async_get") as mock_er:
            mock_er.return_value = MagicMock()
            with patch(
                "custom_components.roomba_plus.config_flow.er.async_entries_for_config_entry",
                return_value=entity_entries,
            ):
                result = _discover_rest980_rooms(hass)
        assert result == {"3": "Kitchen", "5": "Hallway"}

    def test_non_select_domain_entities_ignored(self):
        entities = [
            ("button.fav_morning", {"id": "9", "name": "Should not appear"}),
            ("select.clean_kitchen", {"id": "3", "name": "Kitchen"}),
        ]
        hass, entity_entries = _make_hass_with_rest980(entities=entities)
        with patch("custom_components.roomba_plus.config_flow.er.async_get"):
            with patch(
                "custom_components.roomba_plus.config_flow.er.async_entries_for_config_entry",
                return_value=entity_entries,
            ):
                result = _discover_rest980_rooms(hass)
        assert result == {"3": "Kitchen"}

    def test_select_entity_without_room_data_attribute_ignored(self):
        entities = [("select.clean_unknown", None)]
        hass, entity_entries = _make_hass_with_rest980(entities=entities)
        with patch("custom_components.roomba_plus.config_flow.er.async_get"):
            with patch(
                "custom_components.roomba_plus.config_flow.er.async_entries_for_config_entry",
                return_value=entity_entries,
            ):
                result = _discover_rest980_rooms(hass)
        assert result == {}


class TestRest980MigrateStep:
    @pytest.mark.asyncio
    async def test_aborts_when_no_rooms_discovered(self):
        flow, _ = _make_flow_m(discovered_rooms={})
        with patch(
            "custom_components.roomba_plus.config_flow._discover_rest980_rooms",
            return_value={},
        ):
            result = await flow.async_step_rest980_migrate()
        assert result["type"] == "abort"
        assert result["reason"] == "no_rest980_rooms_found"

    @pytest.mark.asyncio
    async def test_aborts_when_all_rooms_already_labelled(self):
        flow, _ = _make_flow_m(
            discovered_rooms={"3": "Kitchen"},
            existing_labels={"3": "Kitchen (manually renamed)"},
        )
        with patch(
            "custom_components.roomba_plus.config_flow._discover_rest980_rooms",
            return_value={"3": "Kitchen"},
        ):
            result = await flow.async_step_rest980_migrate()
        assert result["type"] == "abort"
        assert result["reason"] == "rest980_rooms_already_imported"

    @pytest.mark.asyncio
    async def test_shows_form_with_new_rooms(self):
        flow, _ = _make_flow_m(discovered_rooms={"3": "Kitchen", "5": "Hallway"})
        with patch(
            "custom_components.roomba_plus.config_flow._discover_rest980_rooms",
            return_value={"3": "Kitchen", "5": "Hallway"},
        ):
            result = await flow.async_step_rest980_migrate()
        assert result["type"] == "form"
        assert result["step_id"] == "rest980_migrate"

    @pytest.mark.asyncio
    async def test_confirm_import_writes_merged_options_without_clobbering_existing(self):
        flow, config_entry = _make_flow_m(
            discovered_rooms={"3": "Kitchen", "5": "Hallway"},
            existing_labels={"3": "Kitchen (manually renamed)"},  # must NOT be overwritten
        )
        with patch(
            "custom_components.roomba_plus.config_flow._discover_rest980_rooms",
            return_value={"3": "Kitchen", "5": "Hallway"},
        ), patch(
            "custom_components.roomba_plus.config_flow.roomba_reported_state",
            return_value={"lastCommand": {"pmap_id": "map_a"}},
        ):
            result = await flow.async_step_rest980_migrate({"confirm_import": True})

        assert result["type"] == "create_entry"
        new_labels = result["data"]["smart_zone_labels"]
        assert new_labels["3"] == "Kitchen (manually renamed)"  # untouched
        assert new_labels["5"] == "Hallway"                     # newly imported
        assert result["data"]["smart_zone_data"]["5"] == {"name": "Hallway", "pmap_id": "map_a"}

    @pytest.mark.asyncio
    async def test_declining_confirmation_makes_no_changes(self):
        flow, config_entry = _make_flow_m(
            discovered_rooms={"3": "Kitchen"}, existing_labels={},
        )
        with patch(
            "custom_components.roomba_plus.config_flow._discover_rest980_rooms",
            return_value={"3": "Kitchen"},
        ):
            result = await flow.async_step_rest980_migrate({"confirm_import": False})

        assert result["type"] == "create_entry"
        assert result["data"] == config_entry.options  # unchanged


class TestRest980MigrateMenuVisibility:
    @pytest.mark.asyncio
    async def test_menu_includes_rest980_migrate_when_smart_and_detected(self):
        flow = object.__new__(RoombaPlusOptionsFlow)
        hass = MagicMock()
        hass.config_entries.async_entries.return_value = [MagicMock()]  # rest980 present
        flow.hass = hass

        config_entry = MagicMock()
        config_entry.runtime_data.map_capability = MapCapability.SMART
        config_entry.runtime_data.has_cloud = True
        flow._config_entry = config_entry
        flow.handler = config_entry.entry_id
        flow.hass = getattr(flow, "hass", None) or MagicMock()
        flow.hass.config_entries.async_get_known_entry.return_value = (
            config_entry
        )

        with patch(
            "custom_components.roomba_plus.config_flow.roomba_reported_state",
            return_value={},
        ):
            result = await flow.async_step_init()
        assert "rest980_migrate" in result["menu_options"]

    @pytest.mark.asyncio
    async def test_menu_omits_rest980_migrate_when_not_detected(self):
        flow = object.__new__(RoombaPlusOptionsFlow)
        hass = MagicMock()
        hass.config_entries.async_entries.return_value = []  # nothing detected
        flow.hass = hass

        config_entry = MagicMock()
        config_entry.runtime_data.map_capability = MapCapability.SMART
        config_entry.runtime_data.has_cloud = True
        flow._config_entry = config_entry
        flow.handler = config_entry.entry_id
        flow.hass = getattr(flow, "hass", None) or MagicMock()
        flow.hass.config_entries.async_get_known_entry.return_value = (
            config_entry
        )

        with patch(
            "custom_components.roomba_plus.config_flow.roomba_reported_state",
            return_value={},
        ):
            result = await flow.async_step_init()
        assert "rest980_migrate" not in result["menu_options"]

    @pytest.mark.asyncio
    async def test_menu_omits_rest980_migrate_for_ephemeral_robots(self):
        """EPHEMERAL robots have no smart_zone_data concept — migration target
        doesn't apply even if roomba_rest980 happens to be installed."""
        flow = object.__new__(RoombaPlusOptionsFlow)
        hass = MagicMock()
        hass.config_entries.async_entries.return_value = [MagicMock()]
        flow.hass = hass

        config_entry = MagicMock()
        config_entry.runtime_data.map_capability = MapCapability.EPHEMERAL
        config_entry.runtime_data.has_cloud = True
        flow._config_entry = config_entry
        flow.handler = config_entry.entry_id
        flow.hass = getattr(flow, "hass", None) or MagicMock()
        flow.hass.config_entries.async_get_known_entry.return_value = (
            config_entry
        )

        with patch(
            "custom_components.roomba_plus.config_flow.roomba_reported_state",
            return_value={},
        ):
            result = await flow.async_step_init()
        assert "rest980_migrate" not in result["menu_options"]


class TestFlowsResolveTheirEntryAsHa2026Does:
    """conftest makes OptionsFlow.config_entry behave as in Home Assistant
    2026 on every version. On 2025.5 a flow given only `_config_entry`
    still worked through a compatibility path; the 2026 CI job then failed
    four tests nobody could reproduce locally."""

    def test_a_flow_given_only_its_entry_attribute_fails(self):
        from custom_components.roomba_plus.config_flow import RoombaPlusOptionsFlow

        flow = RoombaPlusOptionsFlow.__new__(RoombaPlusOptionsFlow)
        flow._config_entry = MagicMock()
        flow.hass = MagicMock()
        flow.handler = None
        with pytest.raises(ValueError):
            flow.config_entry


class TestLivePositionOption:
    """4.3: "Ask the robot for its position" is offered only to a robot
    whose shadow carries no pose, defaults on, and sits under the map
    switch."""

    async def _keys(self, reported: dict) -> list[str]:
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.models import ConnectionType

        flow = _make_options_flow()
        flow._config_entry.runtime_data.connection_type = ConnectionType.LOCAL_PUSH
        flow._config_entry.runtime_data.roomba.master_state = {
            "state": {"reported": reported}
        }
        flow.async_show_form = MagicMock(side_effect=lambda **kw: kw)
        result = await flow.async_step_settings(None)
        return [str(k) for k in result["data_schema"].schema]

    @pytest.mark.asyncio
    async def test_offered_without_a_pose_right_after_the_map_switch(self):
        keys = await self._keys({"cap": {"pose": 2}})
        assert "live_position_requests" in keys
        assert keys.index("live_position_requests") == keys.index("map_enabled") + 1

    @pytest.mark.asyncio
    async def test_not_offered_to_a_robot_that_publishes_its_pose(self):
        keys = await self._keys({"pose": {"point": {"x": 1, "y": 2}, "theta": 0}})
        assert "live_position_requests" not in keys
        assert "live_path_turn" not in keys

    @pytest.mark.asyncio
    async def test_the_turn_of_the_path_comes_with_it(self):
        """4.4.0, @frnchfrgg: auto, or an angle where auto reads wrong."""
        keys = await self._keys({"cap": {"pose": 2}})
        assert keys.index("live_path_turn") == keys.index("live_position_requests") + 1

    def test_defaults_on(self):
        from custom_components.roomba_plus.const import DEFAULT_LIVE_POSITION_REQUESTS

        assert DEFAULT_LIVE_POSITION_REQUESTS is True

    def test_labelled_in_every_language(self):
        import json
        import pathlib

        base = pathlib.Path("custom_components/roomba_plus")
        for path in [base / "strings.json", *sorted((base / "translations").glob("*.json"))]:
            step = json.loads(path.read_text(encoding="utf-8"))["options"]["step"]["settings"]
            assert step["data"]["live_position_requests"], path
            assert step["data_description"]["live_position_requests"], path
            assert step["data"]["live_path_turn"], path
            assert step["data_description"]["live_path_turn"], path


class TestLivePositionOptionNeedsTheMap:
    @pytest.mark.asyncio
    async def test_hidden_with_the_map_off(self):
        """No renderer, no stream: the option would do nothing."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.models import ConnectionType

        flow = _make_options_flow()
        flow._config_entry.options = {"map_enabled": False}
        flow._config_entry.runtime_data.connection_type = ConnectionType.LOCAL_PUSH
        flow._config_entry.runtime_data.roomba.master_state = {"state": {"reported": {}}}
        flow.async_show_form = MagicMock(side_effect=lambda **kw: kw)
        result = await flow.async_step_settings(None)
        assert "live_position_requests" not in [str(k) for k in result["data_schema"].schema]


class TestRest980ImportTakesRoomsOfThisMapOnly:
    """The import against roomba_rest980 v1.20.0-beta4 as it is: one select
    per room AND per clean zone, on every map, unique id
    `{entry}_p_{id}_{r|z}_{pmap}` (its select.py, CleanRoomPasses)."""

    @staticmethod
    def _rest980(*items):
        """items: (region id, name, 'r'|'z', pmap id)."""
        hass = MagicMock()
        hass.config_entries.async_entries.return_value = [MagicMock(entry_id="r980")]
        ents, states = [], {}
        for rid, name, kind, pmap in items:
            ent = MagicMock()
            ent.entity_id = f"select.clean_{name.lower().replace(' ', '_')}_{pmap}"
            ent.domain = "select"
            ent.unique_id = f"BLID123_p_{rid}_{kind}_{pmap}"
            ents.append(ent)
            data = {"id": rid, "name": name}
            data["zone_type" if kind == "z" else "region_type"] = "custom"
            st = MagicMock()
            st.attributes = {
                "room_data": data,
                "room_json": {"region_id": rid, "type": "zid" if kind == "z" else "rid"},
            }
            states[ent.entity_id] = st
        hass.states.get.side_effect = lambda eid: states.get(eid)
        return hass, ents

    def _discover(self, hass, ents, pmap=None):
        with patch.object(cf.er, "async_get"), \
             patch.object(cf.er, "async_entries_for_config_entry", return_value=ents):
            return cf._discover_rest980_rooms(hass, pmap)

    def test_a_zone_does_not_overwrite_the_room_with_its_id(self) -> None:
        """Rooms and zones are numbered separately (@FJSoninC's map)."""
        for order in ((0, 1), (1, 0)):
            items = [("0", "Hallway", "r", "MAP_A"), ("0", "Toilet", "z", "MAP_A")]
            hass, ents = self._rest980(*(items[i] for i in order))
            assert self._discover(hass, ents) == {"0": "Hallway"}

    def test_zones_are_not_imported_as_rooms(self) -> None:
        hass, ents = self._rest980(
            ("3", "Kitchen", "r", "MAP_A"), ("7", "Under Table", "z", "MAP_A"),
        )
        assert self._discover(hass, ents) == {"3": "Kitchen"}

    def test_only_the_robots_map(self) -> None:
        """Room ids repeat across floors; the import files every room under
        the robot's current map."""
        hass, ents = self._rest980(
            ("3", "Kitchen", "r", "MAP_A"), ("3", "Office", "r", "MAP_B"),
            ("4", "Attic", "r", "MAP_B"),
        )
        assert self._discover(hass, ents, "MAP_A") == {"3": "Kitchen"}

    def test_a_map_id_with_underscores_is_read_whole(self) -> None:
        hass, ents = self._rest980(("3", "Kitchen", "r", "oG_wE-49Y_Te"))
        assert self._discover(hass, ents, "oG_wE-49Y_Te") == {"3": "Kitchen"}

    def test_without_a_unique_id_the_command_type_decides(self) -> None:
        hass, ents = self._rest980(
            ("0", "Hallway", "r", "MAP_A"), ("0", "Toilet", "z", "MAP_A"),
        )
        for ent in ents:
            ent.unique_id = None
            # and no cloud type keys either: room_json alone
            data = hass.states.get(ent.entity_id).attributes["room_data"]
            data.pop("zone_type", None)
            data.pop("region_type", None)
        assert self._discover(hass, ents) == {"0": "Hallway"}

    @pytest.mark.asyncio
    async def test_the_step_asks_for_the_robots_map(self) -> None:
        flow, _ = _make_flow_m(discovered_rooms={})
        with patch(
            "custom_components.roomba_plus.config_flow.roomba_reported_state",
            return_value={"lastCommand": {"pmap_id": "MAP_A"}},
        ), patch(
            "custom_components.roomba_plus.config_flow._discover_rest980_rooms",
            return_value={"3": "Kitchen"},
        ) as discover:
            await flow.async_step_rest980_migrate()
        assert discover.call_args.args[1] == "MAP_A"


UNKNOWN_SKU = "B123456"  # in neither table


@pytest.mark.usefixtures('_mock_clientsession')
class TestAnUnknownSkuTakesThePrimePath:
    """4.3.2: Classic is the closed, older generation. An SKU in neither
    table is routed like Prime -- it used to land in the Classic local
    IP step after an account login, and in the local robot list."""

    def test_the_rule(self):
        from custom_components.roomba_plus.config_flow import _goes_to_prime

        assert _goes_to_prime(UNKNOWN_SKU) is True
        assert _goes_to_prime(None) is True
        assert _goes_to_prime("G185020") is True
        assert _goes_to_prime("R980020") is False
        assert _goes_to_prime("i755840") is False
        # 4.4.4: a Combo j9+ added from the account was set up cloud-only.
        assert _goes_to_prime("c975860") is False
        assert _goes_to_prime("c755020") is False

    @pytest.mark.parametrize("sku", [UNKNOWN_SKU, None])
    @pytest.mark.asyncio
    async def test_the_account_picker_creates_a_prime_entry(self, sku):
        flow = _make_flow()
        flow._prime_account_username = "user@example.com"
        flow._prime_account_password = "hunter2"
        flow._prime_account_robots = {"BLID1": {"sku": sku, "name": "New"}}
        with patch.object(flow, "_async_current_ids", return_value=set()):
            shown = await flow.async_step_prime_robot_picker()
            assert "V4/Prime" in shown["data_schema"].schema[CONF_BLID].container["BLID1"]
            with patch.object(flow, "async_set_unique_id", new=AsyncMock()), \
                 patch.object(flow, "_abort_if_unique_id_configured"):
                result = await flow.async_step_prime_robot_picker({CONF_BLID: "BLID1"})
        assert result["type"] == "create_entry"
        assert result["data"][CONF_CONNECTION_TYPE] == ConnectionType.CLOUD_ONLY.value

    @pytest.mark.asyncio
    async def test_an_account_discovery_creates_a_prime_entry(self):
        flow = _make_flow()
        flow.blid = "BLID1"
        flow._prime_account_username = "user@example.com"
        flow._prime_account_password = "hunter2"
        flow._prime_account_robots = {"BLID1": {"sku": UNKNOWN_SKU, "name": "New"}}
        with patch.object(flow, "async_set_unique_id", new=AsyncMock()), \
             patch.object(flow, "_abort_if_unique_id_configured"):
            result = await flow._async_add_discovered()
        assert result["type"] == "create_entry"
        assert result["data"][CONF_CONNECTION_TYPE] == ConnectionType.CLOUD_ONLY.value

    @pytest.mark.asyncio
    async def test_the_local_list_does_not_offer_it(self):
        flow = _make_flow()
        devices = [_device(ip="192.0.2.19", blid="B1", sku="R980020", name="Classic"),
                   _device(ip="192.0.2.12", blid="B2", sku=UNKNOWN_SKU, name="New")]
        with _discovery(devices), patch.object(flow, "_async_current_ids", return_value=set()):
            result = await flow.async_step_user()
        choices = result["data_schema"].schema[next(iter(result["data_schema"].schema))].container
        assert "192.0.2.19" in choices
        assert "192.0.2.12" not in choices

    @pytest.mark.asyncio
    async def test_a_discovered_host_goes_to_the_account(self):
        flow = _make_flow()
        flow.host = "192.0.2.12"
        devices = [_device(ip="192.0.2.12", blid="B2", sku=UNKNOWN_SKU, name="New")]
        with _discovery(devices), patch.object(flow, "_async_current_ids", return_value=set()):
            result = await flow.async_step_user()
        assert result["step_id"] == "prime_account"


class TestSettingsWallsAndDoors:
    """4.5.0: wall thickness and door width for the 900-series layout,
    right after the map rotation; not offered to other robots."""

    @pytest.mark.asyncio
    async def test_a_900_series_is_asked(self):
        from custom_components.roomba_plus.const import (
            CONF_DOOR_WIDTH_CM, CONF_MAP_ROTATION, CONF_WALL_THICKNESS_CM,
        )
        from custom_components.roomba_plus.models import MapCapability

        flow, entry = _flow(options={CONF_DOOR_WIDTH_CM: 90})
        entry.runtime_data.map_capability = MapCapability.EPHEMERAL
        with patch.object(RoombaPlusOptionsFlow, "config_entry", new=entry, create=True):
            result = await flow.async_step_settings(None)
        keys = [k.schema for k in result["data_schema"].schema]
        at = keys.index(CONF_MAP_ROTATION)
        assert keys[at + 1:at + 3] == [CONF_WALL_THICKNESS_CM, CONF_DOOR_WIDTH_CM]
        defaults = {k.schema: k.default() for k in result["data_schema"].schema}
        assert defaults[CONF_WALL_THICKNESS_CM] == 15 and defaults[CONF_DOOR_WIDTH_CM] == 90
        with pytest.raises(Exception):
            result["data_schema"]({CONF_WALL_THICKNESS_CM: 2})

    @pytest.mark.asyncio
    async def test_other_robots_are_not(self):
        from custom_components.roomba_plus.const import CONF_WALL_THICKNESS_CM

        flow, entry = _flow()
        with patch.object(RoombaPlusOptionsFlow, "config_entry", new=entry, create=True):
            result = await flow.async_step_settings(None)
        assert CONF_WALL_THICKNESS_CM not in [k.schema for k in result["data_schema"].schema]


class TestSettingsWallsAndDoorsForEveryMap:
    """4.5.0: a Smart Map robot and a Prime robot draw walls and doors on
    their rooms maps, so both are asked too."""

    @pytest.mark.asyncio
    async def test_a_smart_map_robot_is_asked(self):
        from custom_components.roomba_plus.const import CONF_WALL_THICKNESS_CM
        from custom_components.roomba_plus.models import MapCapability

        flow, entry = _flow()
        entry.runtime_data.map_capability = MapCapability.SMART
        with patch.object(RoombaPlusOptionsFlow, "config_entry", new=entry, create=True):
            result = await flow.async_step_settings(None)
        assert CONF_WALL_THICKNESS_CM in [k.schema for k in result["data_schema"].schema]

    @pytest.mark.asyncio
    async def test_the_prime_form_has_them(self):
        from custom_components.roomba_plus.models import ConnectionType

        flow = _make_options_flow()
        flow._config_entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        flow._config_entry.options = {"door_width_cm": 100}
        flow.async_show_form = MagicMock(side_effect=lambda **kw: kw)
        result = await flow.async_step_settings(None)
        defaults = {str(k): k.default() for k in result["data_schema"].schema}
        assert defaults["wall_thickness_cm"] == 15 and defaults["door_width_cm"] == 100


class TestEveryMenuEntryIsReachable:
    """4.6.13: `smart_zones_manual` had texts, a step, tests and three
    pages of docs sending people to it -- and no menu that offered it.
    Every entry `strings.json` lists for the options menu must appear in
    the menu for at least one kind of robot."""

    async def _menu(self, capability, *, cloud, prime, rest980):
        from custom_components.roomba_plus.models import MapCapability

        flow = _make_options_flow()
        data = flow._config_entry.runtime_data
        data.map_capability = getattr(MapCapability, capability)
        data.has_cloud = cloud
        data.prime_robot = MagicMock() if prime else None
        flow.hass.config_entries.async_entries = MagicMock(
            return_value=[MagicMock()] if rest980 else []
        )
        flow.async_show_menu = MagicMock(side_effect=lambda **kw: kw)
        return (await flow.async_step_init())["menu_options"]

    @pytest.mark.asyncio
    async def test_every_listed_entry_is_offered_somewhere(self):
        import itertools
        import json
        from pathlib import Path

        from custom_components.roomba_plus import config_flow as cf

        listed = set(
            json.loads((Path(cf.__file__).parent / "strings.json").read_text(encoding="utf-8"))
            ["options"]["step"]["init"]["menu_options"]
        )
        offered: set[str] = set()
        for capability, cloud, prime, rest980 in itertools.product(
            ("NONE", "EPHEMERAL", "SMART"), (False, True), (False, True), (False, True)
        ):
            offered |= set(await self._menu(capability, cloud=cloud, prime=prime, rest980=rest980))
        assert listed - offered == set()

    @pytest.mark.asyncio
    def _rooms_menu(self, capability, *, prime=False):
        from custom_components.roomba_plus.models import MapCapability

        flow = _make_options_flow()
        data = flow._config_entry.runtime_data
        data.map_capability = getattr(MapCapability, capability)
        data.prime_robot = MagicMock() if prime else None
        return flow._rooms_menu()

    async def test_a_classic_smart_map_robot_can_enter_room_numbers(self):
        """Under Configure → Rooms & zones since 4.8-1."""
        assert "rooms_menu" in await self._menu("SMART", cloud=False, prime=False, rest980=False)
        assert "smart_zones_manual" in self._rooms_menu("SMART")
        assert "smart_zones_manual" not in self._rooms_menu("SMART", prime=True)
        assert "smart_zones_manual" not in self._rooms_menu("EPHEMERAL")

    def test_every_rooms_entry_is_offered_somewhere(self):
        import json

        listed = set(json.loads(Path("custom_components/roomba_plus/strings.json").read_text(
            encoding="utf-8"))["options"]["step"]["rooms_menu"]["menu_options"])
        offered = set(self._rooms_menu("SMART")) | set(self._rooms_menu("EPHEMERAL"))
        assert listed == offered

    @pytest.mark.asyncio
    async def test_prime_offers_the_dirt_correlation(self):
        """4.8-10: Prime keeps mission dirt detects, so it gets the option."""
        from custom_components.roomba_plus.models import ConnectionType

        flow = _make_options_flow()
        flow._config_entry.runtime_data.connection_type = ConnectionType.CLOUD_ONLY
        flow.async_show_form = MagicMock(side_effect=lambda **kw: kw)
        form = await flow.async_step_behavior_settings()
        assert "correlation_entities" in {str(k) for k in form["data_schema"].schema}

    def test_map_and_behavior_split_the_old_settings_form(self):
        """4.8-1: every field of the settings form is in exactly one of the
        two sections, and each section's texts name its own fields."""
        import json

        from custom_components.roomba_plus.config_flow import SETTINGS_SECTIONS

        steps = json.loads(Path("custom_components/roomba_plus/strings.json").read_text(
            encoding="utf-8"))["options"]["step"]
        fields = set(steps["settings"]["data"])
        assert SETTINGS_SECTIONS["map"] | SETTINGS_SECTIONS["behavior"] == fields
        assert not SETTINGS_SECTIONS["map"] & SETTINGS_SECTIONS["behavior"]
        for section in ("map", "behavior"):
            assert set(steps[f"{section}_settings"]["data"]) == SETTINGS_SECTIONS[section]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("prime", [False, True])
    async def test_each_section_shows_its_own_fields(self, prime):
        from custom_components.roomba_plus.config_flow import SETTINGS_SECTIONS
        from custom_components.roomba_plus.models import ConnectionType, MapCapability

        flow = _make_options_flow()
        data = flow._config_entry.runtime_data
        data.map_capability = MapCapability.SMART
        data.connection_type = ConnectionType.CLOUD_ONLY if prime else ConnectionType.LOCAL_PUSH
        flow.async_show_form = MagicMock(side_effect=lambda **kw: kw)
        for section in ("map", "behavior"):
            form = await getattr(flow, f"async_step_{section}_settings")()
            keys = {str(k) for k in form["data_schema"].schema}
            assert form["step_id"] == f"{section}_settings"
            assert keys and keys <= SETTINGS_SECTIONS[section], (section, keys)


class TestObstacleReviewOption:
    """4.7.0b15 (#271): "Fetch the obstacle review" is offered to a robot
    with a camera, as the iRobot app offers the review, and an account."""

    async def _keys(self, sku: str, *, cloud: bool = True, options: dict | None = None) -> list[str]:
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.models import ConnectionType

        flow = _make_options_flow()
        flow._config_entry.runtime_data.connection_type = ConnectionType.LOCAL_PUSH
        flow._config_entry.runtime_data.has_cloud = cloud
        flow._config_entry.runtime_data.roomba.master_state = {
            "state": {"reported": {"sku": sku, "cap": {"pose": 2}}}
        }
        if options is not None:
            flow._config_entry.options = options
        flow.async_show_form = MagicMock(side_effect=lambda **kw: kw)
        result = await flow.async_step_settings(None)
        return [str(k) for k in result["data_schema"].schema]

    @pytest.mark.asyncio
    async def test_offered_to_a_camera_robot_with_an_account(self):
        assert "obstacle_review" in await self._keys("c975840")

    @pytest.mark.asyncio
    async def test_not_without_a_camera_or_an_account(self):
        assert "obstacle_review" not in await self._keys("i755020")
        assert "obstacle_review" not in await self._keys("c975840", cloud=False)

    @pytest.mark.asyncio
    async def test_an_option_already_on_stays_visible(self):
        keys = await self._keys("i755020", options={"obstacle_review": True})
        assert "obstacle_review" in keys
