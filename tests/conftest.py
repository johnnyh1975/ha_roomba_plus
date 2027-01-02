"""Pytest configuration for Roomba+ tests.

Applies compatibility shims for HA API differences between test environments
and ensures the integration is importable regardless of installed HA version.
"""


def pytest_configure(config):
    """Names that only newer Home Assistant versions have, before any test module is
    imported: AddConfigEntryEntitiesCallback, the vacuum's Segment and CLEAN_AREA, and
    helpers.service_info.dhcp and .zeroconf. Each goes when the oldest supported
    version has it."""
    import dataclasses
    import enum
    import importlib
    import sys
    import types

    # Shim 1: AddConfigEntryEntitiesCallback
    try:
        ep = importlib.import_module("homeassistant.helpers.entity_platform")
        if not hasattr(ep, "AddConfigEntryEntitiesCallback"):
            ep.AddConfigEntryEntitiesCallback = getattr(
                ep, "AddEntitiesCallback", None
            )
    except ImportError:
        pass

    # Shim 2 + 3: vacuum.clean_area symbols (HA 2026.3)
    try:
        vacuum_mod = importlib.import_module("homeassistant.components.vacuum")

        if not hasattr(vacuum_mod, "Segment"):
            @dataclasses.dataclass(slots=True)
            class Segment:
                id: str
                name: str
                group: str | None = None
            vacuum_mod.Segment = Segment

        feature_cls = getattr(vacuum_mod, "VacuumEntityFeature", None)
        if feature_cls is not None and not hasattr(feature_cls, "CLEAN_AREA"):
            existing_values = [m.value for m in feature_cls]
            next_bit = max(existing_values) << 1 if existing_values else 1
            new_cls = enum.IntFlag(
                "VacuumEntityFeature",
                [(m.name, m.value) for m in feature_cls] + [("CLEAN_AREA", next_bit)],
            )
            vacuum_mod.VacuumEntityFeature = new_cls
    except ImportError:
        pass

    # Shim 4: helpers.service_info.dhcp / .zeroconf
    for sub, source_mod, cls_name in (
        ("dhcp", "homeassistant.components.dhcp", "DhcpServiceInfo"),
        ("zeroconf", "homeassistant.components.zeroconf", "ZeroconfServiceInfo"),
    ):
        full_name = f"homeassistant.helpers.service_info.{sub}"
        if full_name in sys.modules:
            continue
        try:
            source = importlib.import_module(source_mod)
            cls = getattr(source, cls_name)
        except (ImportError, AttributeError):
            continue
        shim_mod = types.ModuleType(full_name)
        setattr(shim_mod, cls_name, cls)
        sys.modules[full_name] = shim_mod

    # Speed only, no behaviour: see each function.
    _parse_each_source_once()
    _scan_new_fixtures_only()


import pytest  # noqa: E402  (after pytest_configure, which needs none of it)

# "ci" is the default, "nightly" runs a hundred times the examples without a time limit.
# A failure prints its example and a blob for @reproduce_failure; it becomes an example
# test before it is fixed.
import os as _os  # noqa: E402

from hypothesis import HealthCheck as _HealthCheck, settings as _hyp_settings  # noqa: E402

_hyp_settings.register_profile("ci", max_examples=200, print_blob=True)
_hyp_settings.register_profile(
    "nightly",
    max_examples=20_000,
    deadline=None,
    print_blob=True,
    suppress_health_check=[_HealthCheck.too_slow],
)
# Each mutant runs the tests again, and the first example is slow under mutmut. It runs them
# twice in one process, so a property in a class meets a second instance of that class.
_hyp_settings.register_profile(
    "mutation", max_examples=50, deadline=None,
    suppress_health_check=[_HealthCheck.too_slow, _HealthCheck.differing_executors],
)
_hyp_settings.load_profile(_os.environ.get("HYPOTHESIS_PROFILE", "ci"))


# ── The speed of the suite ──

#: Directories whose own `ast.parse` calls may share one tree per source.
_PARSE_CACHE_ROOTS = ("tests", "scripts")

#: {source: tree} handed out by the cached `ast.parse`, and
#: {source: fingerprint of the tree as parsed}. Module level,
#: so the session check below can see them.
_PARSED_TREES: dict = {}
_FINGERPRINTS: dict = {}


def _tree_fingerprint(tree) -> bytes:
    """Every field, position and attribute of every node. A pickle
    carries each node's whole `__dict__`, so an attribute added later
    (a parent link) changes it as much as a changed field does. About
    ten times cheaper than comparing `ast.dump` output."""
    import hashlib
    import pickle

    return hashlib.blake2b(pickle.dumps(tree, protocol=5)).digest()


def _parse_each_source_once() -> None:
    """Parse each source text once: the guard tests parse the same few hundred files
    thousands of times. Only for calls from tests/ and scripts/, as pytest and
    coverage.py change trees in place. Our own code must not change a shared tree;
    `_cached_trees_are_unchanged` fails the run if it did."""
    import ast
    import os
    import sys

    if getattr(ast.parse, "_roomba_plus_cached", False):
        return
    here = os.path.dirname(os.path.abspath(__file__))
    roots = tuple(
        os.path.join(os.path.dirname(here), name) + os.sep for name in _PARSE_CACHE_ROOTS
    )
    parse = ast.parse
    trees = _PARSED_TREES

    def cached_parse(source, filename="<unknown>", mode="exec", *args, **kwargs):
        caller = sys._getframe(1).f_code.co_filename
        if (
            args
            or set(kwargs) - {"filename"}
            or mode != "exec"
            or not isinstance(source, (str, bytes))
            or not os.path.abspath(caller).startswith(roots)
        ):
            return parse(source, filename, mode, *args, **kwargs)
        tree = trees.get(source)
        if tree is None:
            tree = trees[source] = parse(source, kwargs.get("filename", filename), mode)
            _FINGERPRINTS[source] = _tree_fingerprint(tree)
        return tree

    cached_parse._roomba_plus_cached = True  # type: ignore[attr-defined]
    ast.parse = cached_parse


def _changed_cached_trees(only: "list | None" = None) -> list[str]:
    """Cached trees that no longer match their source: a node changed
    (fields or positions), or an attribute was added to one (the usual
    way to add parent links). The first lines of each, for the report.
    `only` limits the check to those sources."""
    changed = []
    for source, tree in list(_PARSED_TREES.items()):
        if only is not None and source not in only:
            continue
        if _tree_fingerprint(tree) != _FINGERPRINTS.get(source):
            text = source.decode(errors="replace") if isinstance(source, bytes) else source
            changed.append(text.strip().splitlines()[0][:80] if text.strip() else "<empty>")
    return changed


@pytest.fixture(autouse=True, scope="session")
def _cached_trees_are_unchanged():
    """At the end of the run (of each xdist worker): every tree handed
    out by the cached `ast.parse` still matches its source. A test that
    changed one would have changed it for every later test parsing the
    same file. Reported as an error at teardown, which fails the run."""
    yield
    changed = _changed_cached_trees()
    assert not changed, (
        "A test or script changed a tree from ast.parse, which conftest.py "
        f"shares between all callers. Parse a private copy instead. First lines: {changed}"
    )


def _scan_new_fixtures_only() -> None:
    """pytest-asyncio 0.26 looks at every fixture once per test, hundreds of them
    times thousands of tests. There is something to do only after new fixtures were
    registered, so it is skipped while their number is unchanged. Only 0.26 is
    patched: the function is internal."""
    try:
        import pytest_asyncio
        from pytest_asyncio import plugin
    except ImportError:
        return
    if not str(getattr(pytest_asyncio, "__version__", "")).startswith("0.26."):
        return
    scan = getattr(plugin, "_preprocess_async_fixtures", None)
    if scan is None or getattr(scan, "_roomba_plus_cached", False):
        return
    seen: dict[int, int] = {}

    def scan_when_new(collector, processed_fixturedefs):
        manager = collector.config.pluginmanager.get_plugin("funcmanage")
        known = getattr(manager, "_arg2fixturedefs", None)
        if known is None:
            return scan(collector, processed_fixturedefs)
        count = sum(map(len, known.values()))
        if seen.get(id(manager)) == count:
            return None
        scan(collector, processed_fixturedefs)
        seen[id(manager)] = count
        return None

    scan_when_new._roomba_plus_cached = True  # type: ignore[attr-defined]
    plugin._preprocess_async_fixtures = scan_when_new


from unittest.mock import MagicMock  # noqa: F401  (used in annotations)


# No autouse patch of `mission_timer_store.asyncio.run_coroutine_threadsafe` here: that
# is the one global `asyncio`, so every other test would lose its scheduled work. A test
# that needs it patches it for itself.


# The plugin's autouse fixture is async, which synchronous tests cannot use in pytest 9.
# This one does nothing and leaves its other fixtures as they are.
@pytest.fixture(autouse=True)
def enable_event_loop_debug():  # noqa: PT004
    """Neutralise the plugin's async autouse fixture. See note above."""
    return None


#: Where the hand-made hass stubs keep their stores: one directory per
#: process, so parallel workers (`-n auto`) do not share files.
TEST_CONFIG_DIR = __import__("os").path.join(
    __import__("tempfile").gettempdir(), f"roomba_plus_test_{__import__('os').getpid()}"
)


class EntryTasksViaHass:
    """For a hand-written fake config entry: its task methods hand the
    coroutine to `hass`, as Home Assistant's own ConfigEntry does, so a
    test that drives `hass` sees the task (4.5.0: the managers' tasks
    went onto the entry)."""

    def async_create_task(self, hass, target, name=None, eager_start=True):  # type: ignore[no-untyped-def]
        return hass.async_create_task(target, name=name)

    def async_create_background_task(self, hass, target, name, eager_start=True):  # type: ignore[no-untyped-def]
        create = getattr(hass, "async_create_background_task", None)
        if create is None:
            return hass.async_create_task(target, name=name)
        return create(target, name)


def entry_tasks_via_hass(entry: "MagicMock", hass: object) -> "MagicMock":
    """The same for a MagicMock entry, keeping the calls recorded."""
    from unittest.mock import MagicMock

    helper = EntryTasksViaHass()
    entry.async_create_task = MagicMock(
        side_effect=lambda h, target, name=None, eager_start=True:
            helper.async_create_task(hass, target, name=name)
    )
    entry.async_create_background_task = MagicMock(
        side_effect=lambda h, target, name, eager_start=True:
            helper.async_create_background_task(hass, target, name)
    )
    return entry


def close_entry_tasks(entry: "MagicMock") -> "MagicMock":
    """Give a mocked config entry task methods that close their coroutine.

    Work bound to the entry (`entry.async_create_task`, 4.5.0) leaks
    against a bare MagicMock the same way `hass.async_create_task` does;
    see `hass_mock`. The mocks still record their calls.
    """
    import asyncio
    from unittest.mock import MagicMock

    def _close_coroutines(*args: object, **kwargs: object) -> MagicMock:
        for arg in args:
            if asyncio.iscoroutine(arg):
                arg.close()
        return MagicMock()

    entry.async_create_task = MagicMock(side_effect=_close_coroutines)
    entry.async_create_background_task = MagicMock(side_effect=_close_coroutines)
    return entry


def hass_mock(**attrs: object) -> "MagicMock":
    """A stand-in for `hass` that closes the coroutines handed to it. A bare MagicMock
    never schedules them, and Python reports each as "never awaited"; a real one among
    them would not be seen."""
    import asyncio
    from unittest.mock import MagicMock

    from homeassistant.core import HomeAssistant

    from tests.clients import set_by_constructor

    mock = MagicMock()
    mock.mock_add_spec(sorted({*dir(HomeAssistant), *set_by_constructor(HomeAssistant)}))

    def _close_coroutines(*args: object, **kwargs: object) -> MagicMock:
        for arg in args:
            if asyncio.iscoroutine(arg):
                arg.close()
        return MagicMock()

    # A mock with a side effect, not a plain function: tests look at
    # `hass.async_create_task.call_args`.
    mock.async_create_task = MagicMock(side_effect=_close_coroutines)
    mock.async_create_background_task = MagicMock(side_effect=_close_coroutines)

    # All four ways in: `Entity.schedule_update_ha_state()` reaches the loop through
    # `hass.create_task` or `hass.loop.call_soon_threadsafe`. `python -X tracemalloc=8`
    # shows where a leaked coroutine was made.
    mock.create_task = MagicMock(side_effect=_close_coroutines)
    mock.add_job = MagicMock(side_effect=_close_coroutines)
    mock.loop.call_soon_threadsafe = MagicMock(side_effect=_close_coroutines)

    for name, value in attrs.items():
        setattr(mock, name, value)
    return mock


def entry_mock(schedule_on: object = None, **attrs: object) -> "MagicMock":
    """A config entry that closes the coroutines handed to it, as `hass_mock()` does.
    With `schedule_on=hass` they run on `hass.loop` instead, for a test that looks at
    what they did; without it such a test finds nothing done. The calls are recorded
    either way."""
    import asyncio
    from unittest.mock import MagicMock

    from tests.runtime_data import runtime_data

    mock = MagicMock()

    def _close_coroutines(*args: object, **kwargs: object) -> MagicMock:
        for arg in args:
            if asyncio.iscoroutine(arg):
                arg.close()
        return MagicMock()

    def _schedule(*args: object, **kwargs: object) -> MagicMock:
        # A real loop only: the MagicMock `.loop` of `hass_mock()` would take the
        # coroutine and never run it.
        loop = getattr(schedule_on, "loop", None)
        if not isinstance(loop, asyncio.AbstractEventLoop):
            loop = None
        for arg in args:
            if asyncio.iscoroutine(arg):
                if loop is not None:
                    asyncio.ensure_future(arg, loop=loop)
                else:
                    arg.close()
        return MagicMock()

    _handler = _schedule if schedule_on is not None else _close_coroutines
    mock.async_create_background_task = MagicMock(side_effect=_handler)
    mock.async_create_task = MagicMock(side_effect=_handler)
    mock.runtime_data = runtime_data()
    for name, value in attrs.items():
        setattr(mock, name, value)
    return mock


@pytest.fixture(autouse=True)
def _close_coroutines_handed_to_a_mock_loop():
    """Close a coroutine that `run_coroutine_threadsafe` hands to a mocked loop. It is
    held in a closure, so `hass_mock()`, which closes arguments, does not see it. A
    real loop is left alone. Autouse, because the leak is not the test's fault."""
    import asyncio
    from unittest.mock import MagicMock, patch

    real = asyncio.run_coroutine_threadsafe

    def _guarded(coro, loop):
        if isinstance(loop, MagicMock):
            coro.close()
            return MagicMock()
        return real(coro, loop)

    with patch("asyncio.run_coroutine_threadsafe", _guarded):
        yield



@pytest.fixture(autouse=True)
def _mocks_in_the_runtime_data_know_their_class(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.runtime_data import mocks_know_their_class

    mocks_know_their_class(monkeypatch)


@pytest.fixture(autouse=True)
def _isolate_mission_timer_store(monkeypatch: pytest.MonkeyPatch):
    """A mock Store behind every MissionTimerStore, since each test that drives the
    mission callbacks saves through it. `async_load` awaits it, so it is awaitable. A
    test that sets `mts._ha_store` itself keeps its own."""
    from unittest.mock import AsyncMock, MagicMock

    from custom_components.roomba_plus import mission_timer_store as _mts

    def _fake_store(*_args, **_kwargs):
        store = MagicMock()
        store.async_load = AsyncMock(return_value=None)
        store.async_save = AsyncMock()
        return store

    monkeypatch.setattr(_mts, "Store", _fake_store)


# ── OptionsFlow.config_entry as in Home Assistant 2026 ── There it is looked up through
# `handler` on hass and has no setter; 2025.5 still takes the `_config_entry` a test
# sets.

@pytest.fixture(autouse=True)
def _options_flow_config_entry_as_in_ha_2026(monkeypatch):
    from homeassistant import config_entries as _ce

    def _get(self):
        if self.hass is None:
            raise ValueError("The config entry is not available during initialisation")
        return self.hass.config_entries.async_get_known_entry(self._config_entry_id)

    monkeypatch.setattr(_ce.OptionsFlow, "config_entry", property(_get))


# ── Roomba+'s translations, fresh in every test ── The plugin loads them once per
# session. A test without custom integrations enabled leaves an empty entry for its
# language, and the next test would read that.

@pytest.fixture(autouse=True)
def _roomba_plus_translations_fresh(translations_once):
    cache = translations_once.kwargs["return_value"]
    for loaded in cache.loaded.values():
        loaded.discard("roomba_plus")
    yield


@pytest.fixture
def no_command_watch(monkeypatch):
    """For tests about what is sent. The watch after it has its own tests
    and would leave a coroutine behind on a mock entry."""
    from custom_components.roomba_plus import services

    monkeypatch.setattr(services, "watch_for_swallowed_command", MagicMock())
