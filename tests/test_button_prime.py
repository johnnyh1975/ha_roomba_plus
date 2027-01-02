"""Buttons for Prime robots: saved favourites, and locate."""

from __future__ import annotations

from pathlib import Path
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from types import SimpleNamespace
from homeassistant.exceptions import HomeAssistantError
from tests.mission_records import record_of


def _favorite(fav_id="f1", name="Evening", commands=None, deleted=False,
              hidden=False, robot="BLID"):
    """`robot` is the favourite's `commanddefs[].robot_id`.

    Defaults to the blid `_entry()` uses, because the common case is a
    favourite belonging to the robot it is shown under. Pass a different
    value to build another robot's favourite, or `None` for one that
    names no robot at all.

    The old default was a bare `MagicMock()` for `command_defs`, whose
    `asset_id` is a Mock rather than a blid -- which, once favourites
    were filtered per robot, made every fixture look like it belonged to
    somebody else."""
    if commands is None:
        commands = [MagicMock(asset_id=robot)] if robot else []
    favorite = MagicMock(
        favorite_id=fav_id,
        command_defs=commands,
        is_deleted=deleted,
        is_hidden=hidden,
    )
    favorite.name = name
    return favorite


def _entry(favorites=None, raises=False, dock=False):
    """Dock buttons are off by default in these fixtures.

    They are counted separately in TestDockButtons. Leaving them on here
    would make every favourite-count assertion depend on how many dock
    commands exist, which is a different question."""
    entry = MagicMock()
    entry.runtime_data.blid = "BLID"
    entry.runtime_data.prime_status_coordinator.data = {
        "ro-currentstate": {
            "dock": {"cap": {"evac": 0, "pw": 0, "pd": 0}}
        }
    } if not dock else {
        "ro-currentstate": {
            "dock": {"cap": {"evac": 1, "pw": 1, "pd": 2}}
        }
    }
    # Buttons build from the list setup already read, not from a second
    # cloud call -- so the fixture has to provide both shapes.
    entry.runtime_data.prime_favorites = [
        {"id": str(f.favorite_id), "name": f.name}
        for f in (favorites or [])
        if not f.is_deleted and not f.is_hidden and f.command_defs
    ]
    entry.options = {}
    # Buttons are built from the list setup already fetched, not from a
    # second cloud read -- so the fixture has to supply both.
    entry.runtime_data.prime_favorites = [
        {"id": str(f.favorite_id), "name": f.name}
        for f in (favorites or [])
        if not f.is_deleted and not f.is_hidden
    ]
    robot = entry.runtime_data.prime_robot
    entry.runtime_data.prime_rest = robot
    if raises:
        robot.get_favorites = AsyncMock(side_effect=RuntimeError("boom"))
    else:
        robot.get_favorites = AsyncMock(return_value=favorites or [])
    robot.send_routine_command_via_cmd_topic = AsyncMock()
    robot.send_simple_command = AsyncMock()
    return entry


class TestFavouriteButtons:
    """A favourite is a stored routine -- "clean the kitchen and hall on
    deep, twice" -- and pressing it runs that.

    A button rather than a select entry, because there is no state to
    hold: a select would imply the robot is currently "on" one of them."""

    @pytest.fixture(autouse=True)
    def _no_command_watch(self, monkeypatch):
        """These tests are about what is sent; the watch after it (4.6.0)
        is tested in test_services and would leave a coroutine behind on
        a MagicMock entry."""
        from unittest.mock import MagicMock as _MagicMock

        from custom_components.roomba_plus import services as _services

        monkeypatch.setattr(_services, "watch_for_swallowed_command", _MagicMock())


    @pytest.mark.asyncio
    async def test_one_button_per_favourite_plus_locate(self):
        from custom_components.roomba_plus.button_prime import (
            async_build_prime_buttons,
        )

        entities = await async_build_prime_buttons(
            _entry([_favorite("f1"), _favorite("f2")])
        )

        assert len(entities) == 6  # two favourites + locate + clean-zone + repeat + skip

    @pytest.mark.asyncio
    async def test_pressing_sends_every_command_in_order(self):
        """The model allows a list, and "vacuum then mop" is exactly the
        kind of routine people save."""
        from custom_components.roomba_plus.button_prime import (
            async_build_prime_buttons,
        )

        first, second = MagicMock(name="cmd1"), MagicMock(name="cmd2")
        entry = _entry([_favorite("f1", commands=[first, second])])

        buttons = await async_build_prime_buttons(entry)
        await next(b for b in buttons if hasattr(b, "_favorite_id")).async_press()

        sent = [
            c.args[0]
            for c in entry.runtime_data.prime_robot
            .send_routine_command_via_cmd_topic.await_args_list
        ]
        assert sent == [first, second]

    @pytest.mark.asyncio
    async def test_deleted_and_hidden_favourites_are_skipped(self):
        """They stay in the payload. Creating buttons for them would
        offer routines the app no longer shows."""
        from custom_components.roomba_plus.button_prime import (
            async_build_prime_buttons,
        )

        entities = await async_build_prime_buttons(_entry([
            _favorite("f1", deleted=True),
            _favorite("f2", hidden=True),
        ]))

        assert len(entities) == 4  # locate + clean-zone + repeat + skip

    @pytest.mark.asyncio
    async def test_a_favourite_with_no_commands_warns_rather_than_silently_failing(self):
        """The button exists -- it is built from the attribute list,
        which does not know about commands. Pressing it reports the
        problem instead of doing nothing quietly."""
        from custom_components.roomba_plus.button_prime import (
            async_build_prime_buttons,
        )

        entry = _entry([_favorite("f1", commands=[])])
        buttons = await async_build_prime_buttons(entry)
        button = next(b for b in buttons if hasattr(b, "_favorite_id"))

        await button.async_press()

        entry.runtime_data.prime_robot.send_routine_command_via_cmd_topic \
            .assert_not_awaited()

    @pytest.mark.asyncio
    async def test_the_slug_is_keyed_on_the_id(self):
        """A favourite renamed in the app must not break an automation,
        and one deleted must not shift every button after it onto a
        different routine."""
        from custom_components.roomba_plus.button_prime import (
            async_build_prime_buttons,
        )

        buttons = await async_build_prime_buttons(_entry([_favorite("abc", "Renamed")]))
        button = next(b for b in buttons if hasattr(b, "_favorite_id"))

        assert button.suggested_object_id == "favorite_abc"

    @pytest.mark.asyncio
    async def test_no_favourites_still_yields_locate(self):
        """Locate needs none, so an empty or failed list should not cost
        it."""
        from custom_components.roomba_plus.button_prime import (
            async_build_prime_buttons,
        )

        entities = await async_build_prime_buttons(_entry([]))

        # Locate and the clean-zone button, neither of which depends on
        # favourites existing.
        assert len(entities) == 4

    @pytest.mark.asyncio
    async def test_buttons_do_not_re_read_the_favourites(self):
        """ONE cloud read, not three. Setup fetched the list for the
        vacuum attribute; fetching it again here meant two requests for
        the same data within a second, and a third on every press."""
        from custom_components.roomba_plus.button_prime import (
            async_build_prime_buttons,
        )

        entry = _entry([_favorite("f1")])
        await async_build_prime_buttons(entry)

        entry.runtime_data.prime_rest.get_favorites.assert_not_awaited()


class TestLocateButton:
    @pytest.mark.asyncio
    async def test_pressing_sends_find(self):
        from custom_components.roomba_plus.button_prime import PrimeLocateButton

        entry = _entry()
        await PrimeLocateButton("BLID", entry).async_press()

        entry.runtime_data.prime_robot.send_simple_command.assert_awaited_once_with(
            "find"
        )

    def test_no_button_exists_without_a_confirmed_command(self):
        """Classic offers evacuate, power off, sleep, spot clean and map
        training. `find` is the one with a confirmed Prime equivalent.

        The others are absent rather than non-functional -- no command
        has been identified, and a button that does nothing when pressed
        is worse than one that is not there."""
        import inspect

        from custom_components.roomba_plus import button_prime

        source = inspect.getsource(button_prime)

        for absent in ("evac", "dock", "spot", "train", "poweroff"):
            assert f'send_simple_command("{absent}' not in source


class TestFavoritesAttributeAndService:
    """Three routes to the same favourites, each answering a case the
    others cannot.

    Buttons need no setup and work by voice. The `favorites` attribute
    costs no entity and covers automations that iterate, templates, and
    the xiaomi-vacuum-map-card menu, which reads attributes. The
    run_favorite service keys on the ID.

    THE ID IS THE POINT. A name is what the user typed in the iRobot app
    and can change there at any time; an automation keyed on it breaks
    silently. A button or a select could only ever offer the name."""

    @pytest.mark.asyncio
    async def test_the_attribute_carries_id_and_name(self):
        from custom_components.roomba_plus.button_prime import (
            async_favorites_attribute,
        )

        result = await async_favorites_attribute(
            _entry([_favorite("f1", "Evening")])
        )

        assert result == [{"id": "f1", "name": "Evening"}]

    @pytest.mark.asyncio
    async def test_deleted_favourites_are_not_listed(self):
        from custom_components.roomba_plus.button_prime import (
            async_favorites_attribute,
        )

        result = await async_favorites_attribute(
            _entry([_favorite("f1", deleted=True), _favorite("f2", hidden=True)])
        )

        assert result == []

    @pytest.mark.asyncio
    async def test_the_filter_working_is_no_warning(self, caplog):
        """@Baby-scarf: "1 of 1 favourite(s) were not offered", every
        fifteen minutes, for the other robot's favourite on his account."""
        from custom_components.roomba_plus.button_prime import (
            async_favorites_attribute,
        )

        caplog.set_level(logging.DEBUG, logger="custom_components.roomba_plus")
        await async_favorites_attribute(_entry([
            _favorite("f1", robot="OTHER"), _favorite("f2", deleted=True),
            _favorite("f3", hidden=True), _favorite("f4", "_mission_init_config_X"),
        ]))
        assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
        assert "1 deleted, 1 hidden, 1 internal, 1 other robot" in caplog.text

    @pytest.mark.asyncio
    async def test_a_favourite_without_an_id_warns_once_until_the_count_changes(self, caplog):
        from custom_components.roomba_plus.button_prime import (
            async_favorites_attribute,
        )

        caplog.set_level(logging.WARNING, logger="custom_components.roomba_plus")
        entry = _entry([_favorite(None), _favorite("f2")])
        for _ in range(3):
            assert await async_favorites_attribute(entry) == [{"id": "f2", "name": "Evening"}]
        assert caplog.text.count("1 of 2 favourite(s) carry no usable id") == 1

        entry.runtime_data.prime_rest.get_favorites.return_value = [_favorite(None)]
        await async_favorites_attribute(entry)
        assert caplog.text.count("1 of 1 favourite(s) carry no usable id") == 1

class TestFavoriteButtonsAreOptional:
    """On by default, because they are the only route needing no setup.

    Off is for someone with many favourites who drives everything from
    automations: fifteen favourites means fifteen entities on the device
    page, and the attribute plus the service cover that person entirely."""

    @pytest.mark.asyncio
    async def test_buttons_are_created_by_default(self):
        from custom_components.roomba_plus.button_prime import (
            async_build_prime_buttons,
        )

        # One favourite, plus locate and the clean-zone button.
        assert len(await async_build_prime_buttons(_entry([_favorite("f1")]))) == 5

    @pytest.mark.asyncio
    async def test_the_option_suppresses_only_the_favourites(self):
        """Locate stays. It is one entity and has no alternative route --
        no attribute lists it, no service calls it."""
        from custom_components.roomba_plus.button_prime import (
            async_build_prime_buttons,
        )

        entry = _entry([_favorite("f1"), _favorite("f2")])
        entry.options = {"prime_favorite_buttons": False}

        entities = await async_build_prime_buttons(entry)

        # The option suppresses the favourite buttons and nothing else:
        # locate and the clean-zone button stay.
        assert len(entities) == 4
        assert not any(hasattr(e, "_favorite_id") for e in entities)

    def test_the_default_is_on(self):
        from custom_components.roomba_plus.const import (
            DEFAULT_PRIME_FAVORITE_BUTTONS,
        )

        assert DEFAULT_PRIME_FAVORITE_BUTTONS is True


class TestDockButtons:
    """The three dock controls the iRobot app shows.

    Requested by @chairstacker, who screenshotted the app's dock panel:
    Empty Bin, Wash mop / rinse dock, Stop mop dry.

    The wire strings were then confirmed from CommandType's @SerialName
    annotations -- the same source as `find`, which already works. Not
    guessed, which matters: a command the robot accepts and ignores is
    worse than an absent button, and that is why `schedHold` never
    shipped."""

    def test_the_commands_are_the_confirmed_ones(self):
        from custom_components.roomba_plus.button_prime import PRIME_DOCK_COMMANDS

        assert {c.command for c in PRIME_DOCK_COMMANDS} == {
            "evac", "washpad", "stoppaddry", "drypad",
        }

    def test_drying_can_be_started(self):
        """REVERSED after @DaRealGuGu explained the cost.

        `drypad` was excluded because the app does not offer it. But
        stopping the drying leaves no way to restart it except another
        full wash -- a tank of water for nothing.

        The original reasoning conflated two things: guessing at a
        COMMAND is what this project refuses to do, while offering a
        WORKFLOW the app does not is a separate question. `drypad` is a
        confirmed wire string from the same enum as the three a tester
        has now pressed successfully."""
        from custom_components.roomba_plus.button_prime import PRIME_DOCK_COMMANDS

        assert "drypad" in {c.command for c in PRIME_DOCK_COMMANDS}

    def test_the_read_and_plumbing_commands_stay_out(self):
        """`flushsluice`, `flrefill` and `querydock` are in the same
        enum. Nobody has asked for them, none has an effect a user could
        verify, and querydock is a read dressed as a command."""
        from custom_components.roomba_plus.button_prime import PRIME_DOCK_COMMANDS

        commands = {c.command for c in PRIME_DOCK_COMMANDS}
        for absent in ("flushsluice", "flrefill", "querydock"):
            assert absent not in commands

    def test_washing_has_no_stop_button(self):
        """There is no `stopwashpad` in the enum at all, so washing
        evidently runs to completion. `evac`/`stopevac` and
        `drypad`/`stoppaddry` do come in pairs."""
        from custom_components.roomba_plus.button_prime import PRIME_DOCK_COMMANDS

        assert "stopwashpad" not in {c.command for c in PRIME_DOCK_COMMANDS}

    def test_buttons_appear_when_the_dock_supports_them(self):
        # BUILT BY THEIR OWN FUNCTION NOW, not by async_build_prime_buttons.
        # Dock buttons are the ones whose gate reads a shadow field that
        # moves, so button.py re-runs this builder on every shadow
        # instead of once at setup. The gate rule itself is unchanged;
        # only who calls it, and how often.
        from custom_components.roomba_plus.button_prime import (
            PrimeDockButton,
            build_prime_dock_buttons,
        )

        entities = build_prime_dock_buttons(_entry(dock=True))

        assert sum(isinstance(e, PrimeDockButton) for e in entities) == 4

    def test_a_dock_that_cannot_do_something_gets_no_button(self):
        """A robot without a self-emptying base still reports its own
        capabilities happily -- the DOCK flags are what say whether a
        base is there."""
        from custom_components.roomba_plus.button_prime import (
            PrimeDockButton,
            build_prime_dock_buttons,
        )

        entities = build_prime_dock_buttons(_entry(dock=False))

        assert not any(isinstance(e, PrimeDockButton) for e in entities)

    def test_unknown_capabilities_still_get_buttons(self):
        """Only an explicit 0 means absent. A robot that has not reported
        its dock yet must not silently lose the controls."""

        from custom_components.roomba_plus.button_prime import (
            PrimeDockButton,
            build_prime_dock_buttons,
        )

        entry = _entry()
        entry.runtime_data.prime_status_coordinator.data = None

        entities = build_prime_dock_buttons(entry)

        assert sum(isinstance(e, PrimeDockButton) for e in entities) == 4

    @pytest.mark.asyncio
    async def test_pressing_sends_the_wire_string(self):
        from custom_components.roomba_plus.button_prime import (
            PrimeDockButton,
            build_prime_dock_buttons,
        )

        entry = _entry(dock=True)
        buttons = build_prime_dock_buttons(entry)
        empty = next(
            b for b in buttons
            if isinstance(b, PrimeDockButton) and b._command.command == "evac"
        )

        await empty.async_press()

        entry.runtime_data.prime_robot.send_simple_command.assert_awaited_once_with(
            "evac"
        )

    def test_all_three_are_translated_everywhere(self):
        import json
        from pathlib import Path

        from custom_components.roomba_plus.button_prime import PRIME_DOCK_COMMANDS

        base = (
            Path(__file__).resolve().parent.parent
            / "custom_components" / "roomba_plus"
        )
        for locale_file in sorted((base / "translations").glob("*.json")):
            buttons = json.loads(locale_file.read_text(encoding="utf-8"))["entity"]["button"]
            for command in PRIME_DOCK_COMMANDS:
                assert command.key in buttons, f"{locale_file.name}: {command.key}"


def _enabled(entities):
    """Entities a default Home Assistant install exposes."""
    return [
        entity
        for entity in entities
        if getattr(entity, "_attr_entity_registry_enabled_default", True)
    ]


class TestFavouriteButtonsFollowTheList:
    """Buttons were built exactly once, at setup. A favourite created in
    the iRobot app never got one, and a deleted favourite left its
    button behind pointing at an id the server no longer knows.

    This is @DaRealGuGu's schedule-switch problem with a different
    entity type, and it reuses that fix's two lessons: match on the id
    rather than the content, and read the registry rather than a set of
    what this session added.
    """

    @staticmethod
    def _entry(favourites):
        from unittest.mock import MagicMock

        entry = MagicMock()
        entry.runtime_data.blid = "BLID123"
        entry.runtime_data.prime_favorites = favourites
        return entry

    def test_a_button_per_favourite(self):
        from custom_components.roomba_plus.button_prime import (
            build_prime_favorite_buttons,
        )

        buttons = build_prime_favorite_buttons(
            self._entry([{"id": "a1", "name": "Kitchen"}, {"id": "b2"}])
        )

        assert len(buttons) == 2

    def test_an_entry_without_an_id_is_skipped(self):
        """It cannot be run and cannot be identified — a button for it
        would be dead, and its unique_id would collide with the next
        such entry."""
        from custom_components.roomba_plus.button_prime import (
            build_prime_favorite_buttons,
        )

        buttons = build_prime_favorite_buttons(
            self._entry([{"name": "no id"}, {"id": "", "name": "empty"}])
        )

        assert buttons == []

    def test_the_list_is_re_read_on_each_call(self):
        """The whole point: the builder reads `prime_favorites` rather
        than capturing it, so the coordinator refreshing that list
        changes what this produces."""
        from custom_components.roomba_plus.button_prime import (
            build_prime_favorite_buttons,
        )

        favourites = [{"id": "a1"}]
        entry = self._entry(favourites)
        assert len(build_prime_favorite_buttons(entry)) == 1

        favourites.append({"id": "b2"})
        assert len(build_prime_favorite_buttons(entry)) == 2

        favourites.clear()
        assert build_prime_favorite_buttons(entry) == []

    def test_the_refresh_mutates_the_list_in_place(self):
        """Entities were handed this exact list object at setup.
        Rebinding the attribute would leave every button reading the old
        one — which is invisible in tests that only check the
        coordinator."""
        import inspect

        from custom_components.roomba_plus import prime_coordinator

        source = inspect.getsource(
            prime_coordinator.PrimeScheduleCoordinator._async_refresh_favourites
        )

        assert "current.clear()" in source
        assert "current.extend(" in source
        assert "prime_favorites =" not in source

    def test_favourites_have_no_push_channel(self):
        """Recorded because it is the reason for the design. All nine
        named shadows were checked and none carries favourites — they
        are a cloud REST resource, and the robot never learns that one
        changed."""
        import inspect

        from custom_components.roomba_plus import prime_coordinator

        source = inspect.getsource(
            prime_coordinator.PrimeScheduleCoordinator._async_refresh_favourites
        )

        assert "no push channel" in source.lower()


class TestEveryFavouriteButtonIsRegisterable:
    """Home Assistant will not register an entity without a unique id.
    It lives in the state machine and not the registry: it cannot be
    renamed, hidden, assigned to an area, or referred to reliably. The
    UI calls that "Unmanageable".

    `PrimeFavoriteButton` never set one, and no test noticed across
    5445 of them.

    @chairstacker chased it for three rounds as a leftover registry
    entry. His last report ruled that out: the entity tracks his
    favourites exactly — appears when he creates one, updates when he
    adds another, disappears when he deletes it. A stale entry does none
    of those. It was never stale; it was never registered.

    @ratpic83's log carried the other half from a different robot:
    "attempts to attach a device to an entity without a unique ID".
    """

    def test_the_button_has_a_unique_id(self):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.button_prime import (
            PrimeFavoriteButton,
        )

        entry = MagicMock()
        button = PrimeFavoriteButton(
            "BLID123", entry, "8a106edbf128112254cd182814b426bd", "Test_03 UR"
        )

        assert button.unique_id
        assert "8a106edbf128112254cd182814b426bd" in button.unique_id

    def test_two_favourites_do_not_collide(self):
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.button_prime import (
            PrimeFavoriteButton,
        )

        entry = MagicMock()
        first = PrimeFavoriteButton("BLID123", entry, "5ae5e78c", "Kitchen")
        second = PrimeFavoriteButton("BLID123", entry, "8a106edb", "UR")

        assert first.unique_id != second.unique_id

    def test_renaming_in_the_app_does_not_move_the_entity(self):
        """The id is the favourite's own, not its position or name — a
        favourite renamed in the iRobot app must not break an
        automation."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.button_prime import (
            PrimeFavoriteButton,
        )

        entry = MagicMock()
        before = PrimeFavoriteButton("BLID123", entry, "5ae5e78c", "Kitchen")
        after = PrimeFavoriteButton("BLID123", entry, "5ae5e78c", "Küche")

        assert before.unique_id == after.unique_id


class TestNoPrimeEntityShipsWithoutAUniqueId:
    """The census that would have caught the favourite button.

    A missing unique id produces no error, no warning at the entity, and
    no failing test — only an "Unmanageable" row a user has to notice
    and report, which took three rounds.
    """

    def test_every_prime_entity_class_sets_one(self):
        import ast
        import pathlib

        base = pathlib.Path("custom_components/roomba_plus")
        offenders: list[str] = []

        for path in base.glob("*.py"):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                if not isinstance(node, ast.ClassDef):
                    continue
                if not node.name.startswith("Prime"):
                    continue
                # An EntityDescription describes an entity and is not
                # one. It carries a `key`, and the entity built from it
                # is what needs the unique id.
                if node.name.endswith("Description"):
                    continue
                # ENTITIES ONLY. The first version matched on the name
                # and flagged nine coordinators, dataclasses and entity
                # DESCRIPTIONS -- none of which HA registers, and none
                # of which should carry a unique id. A test that fires
                # on nine false positives is one somebody switches off.
                bases = {
                    getattr(b, "id", None) or getattr(b, "attr", None)
                    for b in node.bases
                }
                if not any(
                    base and ("Entity" in base or base.startswith("Prime"))
                    for base in bases
                ):
                    continue
                source = ast.get_source_segment(path.read_text(), node) or ""
                if "_attr_unique_id" in source or "unique_id" in source:
                    continue
                # A base class that concrete subclasses complete is
                # fine; those are named with a leading underscore.
                if node.name.startswith("_"):
                    continue
                offenders.append(f"{path.name}::{node.name}")

        assert not offenders, (
            f"Prime entity classes with no unique_id: {offenders}. "
            "Home Assistant will not register these, so they arrive as "
            "'Unmanageable' and cannot be renamed, hidden or assigned "
            "to an area."
        )


class TestTheRemovalPrefixMatchesTheActualUniqueId:
    """Adding and removing failed differently, which made a wiring bug
    look like a timing one.

    Adding compares against the wanted set and never touches the prefix,
    so a new favourite got its button immediately. Removing scans the
    registry BY prefix — and the prefix was `{blid}_favorite_` while the
    ids are `roomba_plus_{blid}_favorite_`. It matched nothing, so no
    button was ever removed.

    @chairstacker: "Creating a favorite in the app makes it show up in
    HA within a reasonable amount of time. Deleting it in the app has
    not yet removed it." He attributed it to the six-hour refresh. It
    would not have gone away after any amount of waiting.
    """

    def test_the_prefix_is_derived_the_same_way_the_id_is(self):
        """Not asserted as a literal string: a test that hardcodes the
        prefix reproduces the bug it is meant to catch."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.button_prime import (
            PrimeFavoriteButton,
        )

        button = PrimeFavoriteButton("BLID123", MagicMock(), "abc123", "Kitchen")

        assert button.unique_id.startswith("roomba_plus_BLID123_favorite_")

    def test_the_sync_uses_that_prefix(self):
        import inspect

        from custom_components.roomba_plus import button

        source = inspect.getsource(button)

        assert 'favorite_prefix = f"roomba_plus_{config_entry.runtime_data.blid}_favorite_"' in source
        assert 'f"{config_entry.runtime_data.blid}_favorite_"' not in source

    def test_a_real_id_matches_the_real_prefix(self):
        """The check that would have failed before: build an id the way
        production builds it, and match it against the prefix removal
        uses."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.button_prime import (
            PrimeFavoriteButton,
        )

        blid = "0123456789ABCDEF0123456789ABCDEF"
        button = PrimeFavoriteButton(
            blid, MagicMock(), "8a106edbf128112254cd182814b426bd", "Test_03"
        )
        prefix = f"roomba_plus_{blid}_favorite_"

        assert button.unique_id.startswith(prefix), (
            "removal scans the registry by this prefix -- a mismatch "
            "means buttons are added and never removed"
        )


class TestFavouritesBelongToOneRobot:
    """`GET /v1/user/favorites` is ACCOUNT-level. Every config entry was
    building a button for every favourite on the account, so a two-robot
    household saw both robots' favourites under each of them.

    Reported by @scenicsystemsllc, whose severity analysis is the part
    worth keeping: pressing a mislabelled button commands the robot it
    is displayed under — correctly, over that robot's own connection —
    but with a payload built from a *different* robot's map. Usually a
    no-op or an error. In the worst case a region id is coincidentally
    valid on the receiving robot's map too, and it cleans somewhere
    nobody asked for.
    """

    @pytest.mark.asyncio
    async def test_another_robots_favourite_is_excluded(self):
        from custom_components.roomba_plus.button_prime import (
            async_favorites_attribute,
        )

        result = await async_favorites_attribute(
            _entry([
                _favorite("mine", "Kitchen"),
                _favorite("theirs", "Upstairs", robot="OTHER_BLID"),
            ])
        )

        assert result == [{"id": "mine", "name": "Kitchen"}]

    @pytest.mark.asyncio
    async def test_an_unattributable_favourite_is_kept(self):
        """Fails open. A favourite nobody can attribute is better shown
        under every robot than hidden from all of them — the same
        contract the capability gates use. Only an explicit,
        non-matching id excludes."""
        from custom_components.roomba_plus.button_prime import (
            async_favorites_attribute,
        )

        result = await async_favorites_attribute(
            _entry([_favorite("orphan", "Nowhere", robot=None)])
        )

        assert result == [{"id": "orphan", "name": "Nowhere"}]

    @pytest.mark.asyncio
    async def test_a_favourite_naming_several_robots_is_kept(self):
        """A favourite whose command defs span two robots belongs to
        both. Excluding it from either would lose a real control."""
        from unittest.mock import MagicMock

        from custom_components.roomba_plus.button_prime import (
            async_favorites_attribute,
        )

        shared = _favorite(
            "shared", "Both",
            commands=[MagicMock(asset_id="OTHER"), MagicMock(asset_id="BLID")],
        )
        result = await async_favorites_attribute(_entry([shared]))

        assert result == [{"id": "shared", "name": "Both"}]

    def test_the_match_uses_the_stated_id_not_geometry(self):
        """The report suggested filtering by whether region ids exist on
        the robot's pmap. That works, and infers from geometry what the
        record states outright: each command def carries `robot_id`,
        which is `RoutineCommand.asset_id` here."""
        import inspect

        from custom_components.roomba_plus import button_prime

        source = inspect.getsource(button_prime._favorite_is_for)

        assert "asset_id" in source
        assert "pmap" not in source.lower() or "region-id" in source


class TestBothFavouritePathsFilterByRobot:
    """@scenicsystemsllc (#80): the same favourites showed live on
    every robot in his household, including "Vacuum Everywhere" on a
    mop-only Braava.

    `_favorite_is_for` existed and was correct \u2014 wired into the
    favourites *attribute* only. The buttons were built for every
    favourite the account has, and nothing in the filter's own tests
    covered the path that creates entities.
    """

    FOREIGN = "OTHER_ROBOT_BLID"
    MINE = "MY_BLID"

    @staticmethod
    def _raw(robot_id):
        return {
            "id": "fav1",
            "name": "Vacuum Everywhere",
            "commanddefs": [{"robot_id": robot_id, "command": "start"}],
        }

    def test_another_robots_favourite_gets_no_button(self):
        from custom_components.roomba_plus.button_prime import (
            _raw_favorite_is_for,
        )

        assert not _raw_favorite_is_for(self._raw(self.FOREIGN), self.MINE)

    def test_my_own_favourite_does(self):
        from custom_components.roomba_plus.button_prime import (
            _raw_favorite_is_for,
        )

        assert _raw_favorite_is_for(self._raw(self.MINE), self.MINE)

    def test_an_unattributed_favourite_is_kept(self):
        """Fail-open, matching the parsed path: only an explicit
        non-matching id excludes."""
        from custom_components.roomba_plus.button_prime import (
            _raw_favorite_is_for,
        )

        assert _raw_favorite_is_for({"id": "x", "commanddefs": []}, self.MINE)

    def test_the_button_builder_actually_calls_it(self):
        """A filter nothing calls filters nothing \u2014 which is the whole
        bug."""
        import inspect

        from custom_components.roomba_plus.button_prime import (
            build_prime_favorite_buttons,
        )

        source = inspect.getsource(build_prime_favorite_buttons)

        assert "_raw_favorite_is_for" in source

    def test_both_paths_agree_on_the_same_favourite(self):
        """One behaviour, two shapes. If these drift, a favourite can
        show as a button and not in the attribute, or the reverse."""
        from types import SimpleNamespace

        from custom_components.roomba_plus.button_prime import (
            _favorite_is_for,
            _raw_favorite_is_for,
        )

        raw = self._raw(self.FOREIGN)
        parsed = SimpleNamespace(
            command_defs=[SimpleNamespace(asset_id=self.FOREIGN)]
        )

        assert _raw_favorite_is_for(raw, self.MINE) == _favorite_is_for(
            parsed, self.MINE
        )


class TestInternalFavouritesAreHidden:
    """Firmware-internal favourites like
    `_mission_init_config_0123456789ABCDEF0123456789ABCDEF` are not
    something a user created in the app and must not appear as a button
    or in the `favorites` attribute -- the ownership filter only ever
    checked which robot a favourite belongs to, never whether it was a
    real one."""

    def test_build_prime_favorite_buttons_excludes_internal_name(self):
        from custom_components.roomba_plus.button_prime import (
            build_prime_favorite_buttons,
        )

        entry = _entry([
            _favorite("f1", "Kitchen"),
            _favorite("f2", "_mission_init_config_ABCDEF"),
        ])
        buttons = build_prime_favorite_buttons(entry)

        assert {b._favorite_id for b in buttons} == {"f1"}

    @pytest.mark.asyncio
    async def test_async_favorites_attribute_excludes_internal_name(self):
        from custom_components.roomba_plus.button_prime import (
            async_favorites_attribute,
        )

        result = await async_favorites_attribute(_entry([
            _favorite("f1", "Kitchen"),
            _favorite("f2", "_mission_init_config_ABCDEF"),
        ]))

        assert result == [{"id": "f1", "name": "Kitchen"}]


class TestTheSupersededPadDryButtons:
    """@chairstacker asked for the pad-dry button PAIR to be replaced by
    one switch. A switch was built beside them instead, so he ended up
    with three entities for one action — and the logbook noise he was
    trying to get rid of.

    Hidden by default rather than deleted: an automation already calling
    one of these keeps working, and Home Assistant applies this default
    only at first registration, so nobody loses a button they already
    have.
    """

    @staticmethod
    def _spec(key):
        from custom_components.roomba_plus.button_prime import (
            PRIME_DOCK_COMMANDS,
        )

        return next(c for c in PRIME_DOCK_COMMANDS if c.key == key)

    def test_both_buttons_name_their_replacement(self):
        for key in ("prime_start_pad_dry", "prime_stop_pad_dry"):
            assert self._spec(key).deprecated_by is not None, key

    def test_a_current_button_is_not_marked(self):
        """The marker must mean something — if everything carried it,
        it would say nothing."""
        assert self._spec("prime_empty_bin").deprecated_by is None

    def test_the_replacement_switch_actually_exists(self):
        """A marker pointing at an entity nobody built would be worse
        than no marker."""
        from custom_components.roomba_plus import switch as switch_mod

        source = Path(switch_mod.__file__).read_text(encoding="utf-8")

        assert "prime_pad_dry" in source


# ── formerly tests/test_coverage_mid_gaps_3.py ──────────────────────────────────
#
# Mid-sized coverage gaps, third batch — quality scale, test-coverage.
#
# Prime schedules come from the cloud as nested, loosely typed structures.
# The readers must skip what they cannot read, never guess a day or a time,
# and never crash the switch that shows them.

BLID = "PRIMEBTN01"


def _dock_button(monkeypatch, state=None, *, ready_states=(301,), state_attr="state", base_ok=True):
    from custom_components.roomba_plus import button_prime as bp
    from custom_components.roomba_plus.entity import IRobotEntity

    b = bp.PrimeDockButton.__new__(bp.PrimeDockButton)
    b._config_entry = MagicMock()
    b._blid = BLID
    b._live_state = False
    b._command = SimpleNamespace(key="evacuate", command="evac", ready_states=ready_states,
                                 state_attr=state_attr, deprecated_by=None)
    monkeypatch.setattr(IRobotEntity, "available", property(lambda _s: base_ok))
    monkeypatch.setattr(bp.PrimeDockButton, "_current_state", property(lambda _s: state))
    return b


def _state(*, error=None, cycle=None, evac=None):
    """The library's own type: a stand-in had a field the robot does not send."""
    from roombapy_prime.models import CurrentStateShadow

    return CurrentStateShadow.from_json({
        "dock": {"error": error, "state": evac}, "cleanMissionStatus": {"cycle": cycle},
    })


class TestDockButtonAvailability:
    """A dock command is offered only when the dock can carry it out now."""

    def test_unavailable_when_the_entity_itself_is(self, monkeypatch):
        assert _dock_button(monkeypatch, _state(), base_ok=False).available is False

    def test_no_dock_state_yet_does_not_hide_it(self, monkeypatch):
        assert _dock_button(monkeypatch, None).available is True

    def test_a_dock_error_hides_it(self, monkeypatch):
        assert _dock_button(monkeypatch, _state(error=512)).available is False

    @pytest.mark.parametrize("cycle", ["clean", "spot", "dock"])
    def test_a_running_mission_hides_it(self, monkeypatch, cycle):
        assert _dock_button(monkeypatch, _state(cycle=cycle)).available is False

    def test_a_non_numeric_dock_state_does_not_hide_it(self, monkeypatch):
        assert _dock_button(monkeypatch, _state(evac="busy")).available is True

    @pytest.mark.parametrize("evac,erwartet", [(301, True), (302, False)])
    def test_the_ready_states_decide(self, monkeypatch, evac, erwartet):
        assert _dock_button(monkeypatch, _state(evac=evac)).available is erwartet


class TestDockButtonLifecycle:

    def _bare(self):
        from custom_components.roomba_plus.button_prime import PrimeDockButton

        b = PrimeDockButton.__new__(PrimeDockButton)
        b._config_entry = MagicMock()
        b._command = SimpleNamespace(key="evacuate", command="evac")
        return b

    def test_the_current_state_is_read_from_the_status_coordinator(self):
        b = self._bare()
        b._config_entry.runtime_data.prime_status_coordinator.data = {"ro-currentstate": {}}
        assert b._current_state is not None
        b._config_entry.runtime_data.prime_status_coordinator.data = {}
        assert b._current_state is None
        b._config_entry.runtime_data.prime_status_coordinator = None
        assert b._current_state is None

    def test_its_object_id_is_the_command_key(self):
        assert self._bare().suggested_object_id == "evacuate"

    @pytest.mark.asyncio
    async def test_it_listens_to_the_status_coordinator(self, monkeypatch):
        from custom_components.roomba_plus.entity import IRobotEntity

        monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
        b = self._bare()
        b.async_on_remove = MagicMock()
        await b.async_added_to_hass()
        b._config_entry.runtime_data.prime_status_coordinator.async_add_listener.assert_called_once()

    @pytest.mark.asyncio
    async def test_pressing_without_a_robot_does_nothing(self):
        b = self._bare()
        b._config_entry.runtime_data.prime_robot = None
        b._config_entry.runtime_data.prime_rest = b._config_entry.runtime_data.prime_robot
        with pytest.raises(HomeAssistantError) as exc_info:
            await b.async_press()
        assert exc_info.value.translation_key == "robot_not_connected"


class TestZoneCleanButton:

    @pytest.fixture(autouse=True)
    def _no_command_watch(self, monkeypatch):
        """These tests are about what is sent; the watch after it (4.6.0)
        is tested in test_services and would leave a coroutine behind on
        a MagicMock entry."""
        from unittest.mock import MagicMock as _MagicMock

        from custom_components.roomba_plus import services as _services

        monkeypatch.setattr(_services, "watch_for_swallowed_command", _MagicMock())


    def _button(self, monkeypatch, selected):
        from homeassistant.helpers import entity_platform as ep

        from custom_components.roomba_plus import button_prime as bp

        b = bp.PrimeZoneCleanButton.__new__(bp.PrimeZoneCleanButton)
        b._config_entry = MagicMock()
        b._blid = BLID
        b.hass = MagicMock()
        monkeypatch.setattr(bp.PrimeZoneCleanButton, "robot_unique_id", property(lambda _s: "u1"))
        selector = SimpleNamespace(unique_id="u1_prime_zone_select", selected_segment_id=selected)
        other = SimpleNamespace(unique_id="u1_something_else")
        monkeypatch.setattr(ep, "async_get_platforms",
                            lambda _h, _d: [SimpleNamespace(entities={"a": other, "b": selector})])
        return b

    @pytest.mark.asyncio
    async def test_it_cleans_the_selected_room(self, monkeypatch):
        from custom_components.roomba_plus import room_cleaning

        backend = MagicMock()
        backend.clean_segments = AsyncMock()
        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend", lambda *_a: backend)
        await self._button(monkeypatch, "map1/3").async_press()
        backend.clean_segments.assert_awaited_once_with(["map1/3"])

    @pytest.mark.asyncio
    async def test_nothing_selected_is_a_clear_error(self, monkeypatch):
        from homeassistant.exceptions import ServiceValidationError

        with pytest.raises(ServiceValidationError):
            await self._button(monkeypatch, None).async_press()

    @pytest.mark.asyncio
    async def test_no_room_cleaning_support_is_a_clear_error(self, monkeypatch):
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus import room_cleaning

        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend", lambda *_a: None)
        with pytest.raises(ServiceValidationError):
            await self._button(monkeypatch, "map1/3").async_press()


class TestFavoritesAndLocate:

    def test_a_favorite_button_names_its_favorite(self):
        from custom_components.roomba_plus.button_prime import PrimeFavoriteButton

        b = PrimeFavoriteButton.__new__(PrimeFavoriteButton)
        b._favorite_id = "fav-9"
        assert b.extra_state_attributes == {"favorite_id": "fav-9"}

    def test_the_locate_button_has_a_stable_object_id(self):
        from custom_components.roomba_plus.button_prime import PrimeLocateButton

        assert PrimeLocateButton.__new__(PrimeLocateButton).suggested_object_id == "locate"

class TestPrimeStartButtonsAreWatched:
    """4.6.0: the Prime zone and favourite buttons get the command watch."""

    @pytest.mark.asyncio
    async def test_favourite(self, monkeypatch):
        from custom_components.roomba_plus import button_prime
        from custom_components.roomba_plus.button_prime import async_build_prime_buttons

        watched = AsyncMock(side_effect=_through)
        monkeypatch.setattr(button_prime, "async_send_watched", watched)
        entry = _entry([_favorite("f1", commands=[MagicMock(name="cmd")])])
        buttons = await async_build_prime_buttons(entry)
        button = next(b for b in buttons if hasattr(b, "_favorite_id"))
        button.hass = MagicMock()
        await button.async_press()
        assert watched.await_args.args[2] == "favorite"
        entry.runtime_data.prime_robot.send_routine_command_via_cmd_topic.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_zone(self, monkeypatch):
        from custom_components.roomba_plus import button_prime, room_cleaning

        watched = AsyncMock(side_effect=_through)
        monkeypatch.setattr(button_prime, "async_send_watched", watched)
        backend = MagicMock(clean_segments=AsyncMock())
        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend", lambda *_a: backend)
        await TestZoneCleanButton._button(TestZoneCleanButton(), monkeypatch, "map1/3").async_press()
        assert watched.await_args.args[2] == "zone_button"
        backend.clean_segments.assert_awaited_once_with(["map1/3"])


async def _through(hass, entry, what, send):
    """An `async_send_watched` that only sends."""
    return await send()


class TestAPrimePartIsMarkedDoneByItsButton:
    """4.8-11: a done button per Prime part, as Classic has its reset
    buttons, through the same path as the to-do list."""

    @staticmethod
    def _entry(parts, tracker=None):
        from custom_components.roomba_plus.models import ConnectionType, RoombaData

        data = RoombaData(
            blid="0123456789ABCDEF", prime_robot=MagicMock(),
            connection_type=ConnectionType.CLOUD_ONLY,
        )
        data.maintenance = tracker
        listeners = []
        data.prime_parts_coordinator = SimpleNamespace(
            data=parts, async_add_listener=lambda cb: listeners.append(cb) or (lambda: None),
        )
        entry = MagicMock(runtime_data=data, options={}, data={})
        return entry, listeners

    @pytest.mark.asyncio
    async def test_pressing_it_marks_the_parts_entry_done(self):
        from custom_components.roomba_plus.button_prime import PrimePartDoneButton

        tracker = MagicMock()
        tracker.item_for_part.return_value = SimpleNamespace(id="replace.filter")
        tracker.async_done = AsyncMock()
        entry, _ = self._entry({}, tracker)
        button = PrimePartDoneButton("0123456789ABCDEF", "72", entry)

        await button.async_press()

        tracker.item_for_part.assert_called_once_with("72")
        tracker.async_done.assert_awaited_once_with("replace.filter", via="button")
        assert button.translation_key == "part_done_filter"
        assert "_prime_part_" not in button.unique_id, "the part sensors sweep that prefix"

    @pytest.mark.asyncio
    async def test_a_part_without_an_entry_is_refused(self):
        from homeassistant.exceptions import HomeAssistantError

        from custom_components.roomba_plus.button_prime import PrimePartDoneButton

        tracker = MagicMock()
        tracker.item_for_part.return_value = None
        entry, _ = self._entry({}, tracker)
        button = PrimePartDoneButton("0123456789ABCDEF", "999", entry)
        assert button.translation_key == "part_done"
        with pytest.raises(HomeAssistantError):
            await button.async_press()

    def test_one_per_part_as_the_parts_appear(self):
        from custom_components.roomba_plus.button_prime import async_add_prime_part_buttons

        entry, listeners = self._entry({"72": object()})
        added = []
        async_add_prime_part_buttons(entry, lambda ents: added.extend(ents))
        entry.runtime_data.prime_parts_coordinator.data = {"72": object(), "67": object()}
        listeners[0]()
        listeners[0]()
        assert sorted(b._part_id for b in added) == ["67", "72"]

    @staticmethod
    def _registered(hass, parts):
        """A real config entry and registry; the coordinator's listener is
        called by hand."""
        from homeassistant.helpers import entity_registry as er
        from pytest_homeassistant_custom_component.common import MockConfigEntry

        from custom_components.roomba_plus.const import DOMAIN
        from custom_components.roomba_plus.models import ConnectionType, RoombaData

        entry = MockConfigEntry(domain=DOMAIN, data={})
        entry.add_to_hass(hass)
        data = RoombaData(blid="0123456789ABCDEF", prime_robot=MagicMock(),
                          connection_type=ConnectionType.CLOUD_ONLY)
        listeners = []
        data.prime_parts_coordinator = SimpleNamespace(
            data=parts, async_add_listener=lambda cb: listeners.append(cb) or (lambda: None),
        )
        entry.runtime_data = data
        reg = er.async_get(hass)

        def _add(buttons):
            for button in buttons:
                reg.async_get_or_create("button", DOMAIN, button.unique_id, config_entry=entry)

        def _has(pid):
            return reg.async_get_entity_id(
                "button", DOMAIN, f"roomba_plus_0123456789ABCDEF_part_done_{pid}") is not None

        return entry, data, listeners, _add, _has

    @pytest.mark.asyncio
    async def test_none_for_a_part_the_dock_cannot_have_and_old_ones_go(self, hass):
        """A dust bag on a dock that does not evacuate gets no button, as
        it gets no list entry; the button b1 made for it goes (review
        4.8, C8)."""
        from homeassistant.helpers import entity_registry as er

        from custom_components.roomba_plus import button_prime
        from custom_components.roomba_plus.const import DOMAIN

        entry, data, _listeners, add, has = self._registered(
            hass, {"147": object(), "72": object()})
        data.prime_status_coordinator = SimpleNamespace(
            data={"ro-currentstate": {"dock": {"cap": {"evac": 0}}}},
        )
        er.async_get(hass).async_get_or_create(
            "button", DOMAIN, "roomba_plus_0123456789ABCDEF_part_done_147", config_entry=entry)
        button_prime.async_add_prime_part_buttons(entry, add, hass)
        assert has("72") and not has("147")

    @pytest.mark.asyncio
    async def test_a_part_missing_from_one_answer_keeps_its_button(self, hass):
        """The sweep ran on every answer, and a part it swept never came
        back (review of 1706010, F3)."""
        from custom_components.roomba_plus import button_prime

        entry, data, listeners, add, has = self._registered(
            hass, {"67": object(), "72": object()})
        button_prime.async_add_prime_part_buttons(entry, add, hass)
        data.prime_parts_coordinator.data = {"72": object()}
        listeners[0]()
        assert has("67")
        # Missing while another part appears: swept, and made again.
        data.prime_parts_coordinator.data = {"72": object(), "68": object()}
        listeners[0]()
        assert not has("67")
        data.prime_parts_coordinator.data = {"67": object(), "68": object(), "72": object()}
        listeners[0]()
        assert has("67") and has("68") and has("72")


def test_the_locate_button_has_no_category():
    """4.8-3: like Classic's Find robot."""
    from custom_components.roomba_plus.button_prime import PrimeLocateButton

    assert PrimeLocateButton("BLID", _entry()).entity_category is None


class TestSkipRoomOnPrime:
    """4.9.1, Card I37: Classic's skip button on a Prime robot."""

    @staticmethod
    def _button(**status):
        from custom_components.roomba_plus.button_prime import PrimeSkipRoomButton

        entry = _entry()
        entry.runtime_data.prime_status_coordinator.data = {
            "ro-currentstate": {"cleanMissionStatus": status},
        }
        return PrimeSkipRoomButton("BLID", entry)

    @pytest.mark.parametrize(("cycle", "phase", "available"), [
        ("clean", "run", True),
        ("clean", "stop", False),
        ("dock", "hmUsrDock", False),
        ("none", "charge", False),
        ("train", "run", False),
        (None, None, False),
    ])
    def test_only_while_the_robot_cleans(self, monkeypatch, cycle, phase, available):
        monkeypatch.setattr("custom_components.roomba_plus.entity.is_locally_available",
                            lambda _blid: True)
        assert self._button(cycle=cycle, phase=phase).available is available

    def test_no_state_yet(self):
        button = self._button()
        button._config_entry.runtime_data.prime_status_coordinator.data = None
        assert button.available is False

    @pytest.mark.asyncio
    async def test_it_follows_the_mission(self, monkeypatch):
        """Without the listener it would keep the state of its setup."""
        from custom_components.roomba_plus.entity import IRobotEntity

        monkeypatch.setattr(IRobotEntity, "async_added_to_hass", AsyncMock())
        button = self._button(cycle="clean", phase="run")
        await button.async_added_to_hass()
        listen = button._config_entry.runtime_data.prime_status_coordinator.async_add_listener
        listen.assert_called_once_with(button.schedule_update_ha_state)

    @pytest.mark.asyncio
    async def test_pressing_it_is_the_vacuums_skip(self, hass):
        from homeassistant.helpers import entity_registry as er

        button = self._button(cycle="clean", phase="run")
        button.hass = hass
        er.async_get(hass).async_get_or_create(
            "vacuum", "roomba_plus", button.robot_unique_id, suggested_object_id="mini",
        )
        calls = []

        async def send_command(call):
            calls.append(dict(call.data))

        hass.services.async_register("vacuum", "send_command", send_command)
        await button.async_press()
        assert calls == [{"entity_id": "vacuum.mini", "command": "skip"}]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(("cap", "offered"), [({"mc": 0}, False), ({"mc": 3}, True), ({}, True)])
    async def test_only_a_robot_that_says_no_goes_without(self, cap, offered):
        from custom_components.roomba_plus.button_prime import (
            PrimeSkipRoomButton,
            async_build_prime_buttons,
        )
        from custom_components.roomba_plus.prime_coordinator import PrimeStatusCoordinator

        entry = _entry()
        entry.runtime_data.prime_status_coordinator.data[
            PrimeStatusCoordinator.CLASSIC_SHADOW_KEY] = {"cap": cap}
        built = await async_build_prime_buttons(entry)
        assert any(isinstance(b, PrimeSkipRoomButton) for b in built) is offered


class TestRepeatLastMissionOnPrime:
    """4.8-10: the newest mission that says what it was asked to clean."""

    @staticmethod
    def _button(*records):
        from custom_components.roomba_plus.button_prime import PrimeRepeatMissionButton
        from custom_components.roomba_plus.mission_store import MissionStore

        store = MissionStore()
        for n, record in enumerate(records):
            assert store.append_validated(record_of({"id": f"p_{n}", "result": "completed", **record}))
        entry = _entry()
        entry.runtime_data.mission_store = store
        button = PrimeRepeatMissionButton("BLID", entry)
        button.hass = MagicMock()
        return button, entry

    @pytest.mark.asyncio
    async def test_rooms_and_zones_on_their_map_in_their_mode(self, monkeypatch):
        from custom_components.roomba_plus import room_cleaning

        button, _entry_ = self._button(
            {"scope": "rooms", "requested_region_ids": ["7", "3"],
             "requested_zone_ids": ["3"], "requested_map_id": "M1",
             "cmd": {"operatingMode": 6}},
            {"scope": None},  # a record that says nothing is skipped
        )
        backend = MagicMock(clean_rooms=AsyncMock())
        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend", lambda *_a: backend)
        sent = []

        async def _watched(_hass, _entry, what, send):
            sent.append(what)
            return await send()

        monkeypatch.setattr("custom_components.roomba_plus.button_prime.async_send_watched", _watched)
        await button.async_press()
        backend.clean_rooms.assert_awaited_once_with(["M1/7", "M1/zid_3"], operating_mode=[6, 6])
        assert sent == ["repeat_last_mission"]

    @pytest.mark.asyncio
    async def test_a_whole_home_mission_is_a_start(self, monkeypatch):
        button, _ = self._button({"scope": "whole_home"})
        registry = MagicMock()
        registry.async_get_entity_id.return_value = "vacuum.robot"
        monkeypatch.setattr(
            "homeassistant.helpers.entity_registry.async_get", lambda _hass: registry
        )
        button.hass.services.async_call = AsyncMock()
        await button.async_press()
        button.hass.services.async_call.assert_awaited_once_with(
            "vacuum", "start", {"entity_id": "vacuum.robot"}, blocking=True,
        )

    @pytest.mark.asyncio
    async def test_a_record_from_before_4_8_is_not_guessed(self, monkeypatch):
        """No map and no zone list: a zone would be sent as the room of
        its number (review 4.8, C6)."""
        from homeassistant.exceptions import ServiceValidationError

        from custom_components.roomba_plus import room_cleaning

        button, _ = self._button({"scope": "rooms", "requested_region_ids": ["200"]})
        backend = MagicMock(clean_rooms=AsyncMock())
        monkeypatch.setattr(room_cleaning, "async_get_room_cleaning_backend", lambda *_a: backend)
        with pytest.raises(ServiceValidationError) as err:
            await button.async_press()
        assert err.value.translation_key == "repeat_mission_unknown"
        backend.clean_rooms.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_no_mission_no_repeat(self):
        from homeassistant.exceptions import ServiceValidationError

        button, _ = self._button()
        with pytest.raises(ServiceValidationError):
            await button.async_press()

    @pytest.mark.asyncio
    async def test_it_is_among_the_prime_buttons(self):
        from custom_components.roomba_plus.button_prime import (
            PrimeRepeatMissionButton,
            async_build_prime_buttons,
        )

        entities = await async_build_prime_buttons(_entry())
        assert any(isinstance(e, PrimeRepeatMissionButton) for e in entities)
