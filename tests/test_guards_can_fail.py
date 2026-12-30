"""Each guard must go RED when its subject breaks.

Nineteen guard scripts run in CI. Eleven had a test; eight did not, so
nothing verified they could still fail. That matters more than it
sounds: a guard is written against a defect that existed once, and
nothing stops it drifting out of alignment with the code it watches. A
guard that quietly stopped matching looks exactly like a guard that
keeps finding nothing.

This review produced a live example of the same failure at the test
layer. `test_the_jump_covers_every_early_version` asserted that the
string `"3 <= current < 10"` appears in the migration source. It did —
inside a branch that versions 4 to 9 never entered, so entries on those
versions matched nothing, never advanced, and Home Assistant refused to
load them. The assertion was green throughout.

METHOD. Every guard resolves its subject through a module-level path
constant (`COMPONENT`, `ROOT`, `MANIFEST`, `BASELINE`). Each test below
points that constant at a temporary tree containing a deliberate
defect, then asserts `main()` returns non-zero. No test mutates the real
repository.

Two deliberate omissions: the guards are NOT asserted to return 0
against the real tree here — CI already runs them for that, and
duplicating it would make this file fail for reasons that have nothing
to do with whether a guard can fail.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"


def _load(name: str):
    """Import a guard script as a module, without executing main()."""
    spec = importlib.util.spec_from_file_location(
        f"_guard_{name}", _SCRIPTS / f"{name}.py"
    )
    assert spec and spec.loader, name
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class TestClientAttributeGuard:
    """An attribute read off the robot client that roombapy lacks.

    The real incident: `roomba_connected` was renamed to `connected`
    upstream and mypy saw nothing, because the client is typed `Any` on
    the entity base.
    """

    def test_it_reports_an_attribute_the_client_does_not_have(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_client_attributes")
        (tmp_path / "fake_entity.py").write_text(
            "def read(self):\n"
            "    return self.roomba.definitely_not_a_roombapy_attribute\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(guard, "COMPONENT", tmp_path)

        assert guard.main() == 1

    def test_it_passes_on_a_real_attribute(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The other half: a guard that always fails is equally useless."""
        guard = _load("check_client_attributes")
        (tmp_path / "fake_entity.py").write_text(
            "def read(self):\n    return self.roomba.connected\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(guard, "COMPONENT", tmp_path)

        assert guard.main() == 0


class TestCiPinGuard:
    """A workflow installing a different library version than the
    manifest pins — CI then tests a build nobody runs."""

    # A minimum counts as the pin (4.5.2): hassfest asks for
    # `roombapy>=2.0.2` once Home Assistant itself pins roombapy.
    @pytest.mark.parametrize("requirement", ["roombapy==2.0.2", "roombapy>=2.0.2"])
    def test_it_reports_a_workflow_that_disagrees_with_the_manifest(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, requirement: str
    ) -> None:
        guard = _load("check_ci_pins_match_manifest")

        manifest = tmp_path / "manifest.json"
        manifest.write_text(
            json.dumps({"domain": "roomba_plus", "requirements": [requirement]}),
            encoding="utf-8",
        )
        workflows = tmp_path / "workflows"
        workflows.mkdir()
        (workflows / "ci.yml").write_text(
            "jobs:\n  test:\n    steps:\n"
            "      - run: pip install roombapy==1.9.1\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(guard, "MANIFEST", manifest)
        monkeypatch.setattr(guard, "WORKFLOWS", workflows)

        assert guard.main() == 1


class TestMarkdownLinkGuard:
    """A link in the docs pointing at a file or heading that is not there."""

    def test_it_reports_a_link_to_a_missing_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_markdown_links")
        (tmp_path / "README.md").write_text(
            "See [the manual](docs/NOT_THERE.md).\n", encoding="utf-8"
        )
        monkeypatch.setattr(guard, "ROOT", tmp_path)

        assert guard.main() == 1


class TestDocNameGuard:
    """A name in the docs the code does not have, or a product link to a
    file the repository does not have (scripts/check_doc_names.py, 4.6.0).
    The docs review for 4.6.0 found about twenty such names by hand."""

    def test_it_reports_names_the_code_does_not_have(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_doc_names")
        (tmp_path / "docs").mkdir()
        (tmp_path / "README.md").write_text(
            "Call `roomba_plus.reset_everything`, listen for `roomba_plus_mission_done`,\n"
            "and show `image.<robot>_mapp`.\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(guard, "ROOT", tmp_path)

        found = guard.problems()
        assert len(found) == 3, found

    def test_real_names_pass(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_doc_names")
        (tmp_path / "docs").mkdir()
        (tmp_path / "README.md").write_text(
            "Call `roomba_plus.clean_room`, listen for `roomba_plus_mission_result`,\n"
            "and show `image.<robot>_map` or `event.{name}_command`.\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(guard, "ROOT", tmp_path)

        assert guard.problems() == []

    def test_it_reports_a_menu_path_the_dialog_does_not_have(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The to-do list option is under Maintenance → Settings; the
        dashboard example put it straight under Maintenance."""
        guard = _load("check_doc_names")
        (tmp_path / "docs").mkdir()
        (tmp_path / "README.md").write_text(
            "Configure → Maintenance → Show maintenance as a to-do list\n"
            "Configure → Settings → *Cleaning reminders*\n"
            "Configure → Maintenance → Settings → *Cleaning reminders* and\n"
            "Configure → Behavior → *Send home after a pause (minutes)*.\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(guard, "ROOT", tmp_path)

        found = guard.problems()
        assert len(found) == 2, found
        assert "README.md:1" in found[0] and "README.md:2" in found[1]

    def test_it_reports_a_product_link_to_a_missing_doc(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_doc_names")
        monkeypatch.setattr(guard, "ROOT", tmp_path)  # a repository without docs/

        found = guard.broken_product_links()
        assert any("docs/troubleshooting/installing.md" in f for f in found), found
        assert any("docs/care/de/README.md" in f for f in found), found


class TestBlueprintGuard:
    """`!input` inside a template: Home Assistant does not substitute it
    there, and the automation does not load. The guard replaced it with
    `True` and passed three such blueprints."""

    def _check(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, template: str) -> int:
        guard = _load("validate_blueprints")
        (tmp_path / "b.yaml").write_text(
            "blueprint:\n  name: b\n  domain: automation\n"
            "  input:\n    robot:\n      selector:\n        text:\n"
            "variables:\n  robot: !input robot\n"
            f"conditions:\n  - condition: template\n    value_template: '{template}'\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(guard, "BLUEPRINTS_DIR", tmp_path)
        return guard.main()

    def test_it_reports_an_input_inside_a_template(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert self._check(tmp_path, monkeypatch, "{{ (!input robot) == 1 }}") == 1

    def test_the_variable_passes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        assert self._check(tmp_path, monkeypatch, "{{ robot == 1 }}") == 0


class TestRoombapyPrimePinGuard:
    """The manifest pin and the workflow pin must agree — the manifest is
    the only pin a user gets."""

    def test_it_reports_a_workflow_pinning_a_different_version(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_roombapy_prime_pin")

        manifest = tmp_path / "manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "domain": "roomba_plus",
                    "requirements": ["roombapy-prime[map]==0.4.0b2"],
                }
            ),
            encoding="utf-8",
        )
        workflows = tmp_path / "workflows"
        workflows.mkdir()
        (workflows / "ci.yml").write_text(
            "jobs:\n  test:\n    steps:\n"
            "      - run: pip install roombapy-prime==0.2.9\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(guard, "MANIFEST_PATH", manifest)
        monkeypatch.setattr(guard, "WORKFLOW_DIR", workflows)

        assert guard.main() == 1


class TestGuardsWithoutANegativeControlHere:
    """Two scripts are deliberately not covered above. Recorded so the
    gap is a decision rather than an oversight."""

    def test_the_typing_baseline_guard_runs_mypy_itself(self) -> None:
        """`check_typing_baseline` shells out to mypy over the whole
        package. A negative control would have to run it too — about a
        minute per assertion, for a guard whose failure path is three
        lines of parsing a number out of mypy's output. CI runs the real
        thing on every push.
        """
        guard = _load("check_typing_baseline")
        assert guard.BASELINE == 0, (
            "the baseline moved off zero — if that is deliberate, this "
            "file's reasoning for skipping a negative control no longer "
            "holds, because the parsing branch is then live"
        )

    def test_the_vendor_read_audit_is_a_report_not_a_guard(self) -> None:
        """`audit_unguarded_vendor_reads` says so in its own first line:
        run on demand, not in CI. It has no failure path to control
        against — counting it among the guards was a miscount.
        """
        source = (_SCRIPTS / "audit_unguarded_vendor_reads.py").read_text(
            encoding="utf-8"
        )
        assert "return 1" not in source


class TestLateImportGuard:
    """A late import that guards no cycle is cargo cult — and each one
    hides a real cycle-guarding import in the noise."""

    def test_it_reports_a_late_import_with_no_cycle_to_avoid(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_late_imports")

        # `alpha` imports `beta` late; `beta` does not import `alpha`
        # back, so there is no cycle for the late import to avoid.
        (tmp_path / "alpha.py").write_text(
            "def work():\n"
            "    from .beta import helper  # noqa: PLC0415\n"
            "    return helper()\n",
            encoding="utf-8",
        )
        (tmp_path / "beta.py").write_text(
            "def helper():\n    return 1\n", encoding="utf-8"
        )
        monkeypatch.setattr(guard, "PACKAGE", tmp_path)
        monkeypatch.setattr(guard, "NON_CYCLE_REASONS", {})

        assert guard.main() == 1

    def test_a_late_import_that_does_avoid_a_cycle_passes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The distinction the guard exists to make."""
        guard = _load("check_late_imports")

        (tmp_path / "alpha.py").write_text(
            "def work():\n"
            "    from .beta import helper  # noqa: PLC0415\n"
            "    return helper()\n",
            encoding="utf-8",
        )
        (tmp_path / "beta.py").write_text(
            "from .alpha import work\n\n\ndef helper():\n    return work\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(guard, "PACKAGE", tmp_path)
        monkeypatch.setattr(guard, "NON_CYCLE_REASONS", {})

        assert guard.main() == 0


class TestIssueIdGuard:
    """4.6.12 made four shared repair ids per robot; a copy with one of
    them shared again passed the whole suite (independent review, 28.11.)."""

    def _package(self, tmp_path: Path, issue_id: str) -> Path:
        (tmp_path / "repairs.py").write_text(
            "from homeassistant.helpers import issue_registry as ir\n\n\n"
            "def raise_it(hass, config_entry):\n"
            f"    issue_id = {issue_id}\n"
            "    ir.async_create_issue(hass, 'roomba_plus', issue_id, is_fixable=False)\n",
            encoding="utf-8",
        )
        return tmp_path

    def test_it_reports_an_id_shared_by_every_robot(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_issue_ids")
        monkeypatch.setattr(guard, "PACKAGE", self._package(tmp_path, '"dock_contact_health"'))
        monkeypatch.setattr(guard, "NOT_PER_ROBOT", {})
        assert guard.main() == 1

    def test_an_id_with_the_entry_passes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_issue_ids")
        monkeypatch.setattr(
            guard, "PACKAGE",
            self._package(tmp_path, 'f"dock_contact_health_{config_entry.entry_id}"'),
        )
        monkeypatch.setattr(guard, "NOT_PER_ROBOT", {})
        assert guard.main() == 0

    def test_a_listed_function_that_raises_nothing_is_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_issue_ids")
        monkeypatch.setattr(
            guard, "PACKAGE",
            self._package(tmp_path, 'f"x_{config_entry.entry_id}"'),
        )
        monkeypatch.setattr(guard, "NOT_PER_ROBOT", {"repairs.gone": "reason"})
        assert guard.main() == 1


class TestTextCodeMatchGuard:
    """A text that asks for what the code does not pass, or names a menu
    entry the dialog does not have (4.9.2)."""

    TEXTS = {
        "exceptions": {"unreachable": {"message": "No answer from {host}."}},
        "issues": {"unnamed": {
            "title": "{name}: unnamed", "description": "Go to Configure → Map.",
            "fix_flow": {"step": {"init": {"description": "{from_the_flow}"}}},
        }},
        "options": {"step": {"init": {"menu_options": {"map_settings": "Map"}}}},
    }
    RAISES = "raise HomeAssistantError(translation_key='{key}', translation_placeholders={passed})"

    def _problems(self, source: str) -> list[str]:
        guard = _load("check_text_code_match")
        return guard.code_problems(self.TEXTS, {"m.py": source})[0]

    def test_a_placeholder_nobody_passes(self) -> None:
        assert self._problems(self.RAISES.format(key="unreachable", passed="{'address': 1}"))
        assert self._problems("raise ConfigEntryNotReady(translation_key='unreachable')")
        assert not self._problems(self.RAISES.format(key="unreachable", passed="{'host': 1}"))

    def test_a_key_without_a_text_in_either_branch(self) -> None:
        issue = "ir.async_create_issue(translation_key={}, translation_placeholders={{'name': 1}})"
        assert self._problems(issue.format("'gone' if refused else 'unnamed'"))
        assert not self._problems(issue.format("'unnamed'")), "the flow fills its own steps"

    def test_what_is_built_at_run_time_is_counted(self) -> None:
        guard = _load("check_text_code_match")
        source = self.RAISES.format(key="unreachable", passed="described(exc)")
        assert guard.code_problems(self.TEXTS, {"m.py": source}) == ([], 1)

    def test_a_translation_that_differs(self) -> None:
        import copy

        guard = _load("check_text_code_match")
        german = copy.deepcopy(self.TEXTS)
        german["options"]["step"]["init"]["menu_options"]["map_settings"] = "Karte"
        german["issues"]["unnamed"]["description"] = "Konfigurieren → Karte."
        assert not guard.menu_path_problems(self.TEXTS, {"de": german})
        assert not guard.language_problems(self.TEXTS, german, "de")
        german["issues"]["unnamed"]["description"] = "Konfigurieren → Plan."
        german["exceptions"]["unreachable"]["message"] = "Keine Antwort."
        assert len(guard.menu_path_problems(self.TEXTS, {"de": german})) == 1
        assert len(guard.language_problems(self.TEXTS, german, "de")) == 1


class TestDelaySaveGuard:
    """Two delayed saves without a flush survived until the independent
    review of 28.11.; ARCHITECTURE said "nothing enforces it"."""

    _SAVE = (
        "class Keeper:\n"
        "    def touch(self):\n"
        "        self._store.async_delay_save(self._payload, 5)\n"
    )

    def test_it_reports_a_delayed_save_nobody_flushes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_delay_saves")
        (tmp_path / "keeper.py").write_text(self._SAVE, encoding="utf-8")
        monkeypatch.setattr(guard, "PACKAGE", tmp_path)
        monkeypatch.setattr(guard, "NO_FLUSH_NEEDED", {})
        assert guard.main() == 1

    def test_a_flush_on_removal_passes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_delay_saves")
        (tmp_path / "keeper.py").write_text(
            self._SAVE
            + "    async def async_will_remove_from_hass(self):\n"
            "        await self._store.async_save(self._payload())\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(guard, "PACKAGE", tmp_path)
        monkeypatch.setattr(guard, "NO_FLUSH_NEEDED", {})
        assert guard.main() == 0

    def test_a_flush_nobody_calls_is_no_flush(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_delay_saves")
        (tmp_path / "keeper.py").write_text(
            self._SAVE
            + "    async def async_flush(self):\n"
            "        await self._store.async_save(self._payload())\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(guard, "PACKAGE", tmp_path)
        monkeypatch.setattr(guard, "NO_FLUSH_NEEDED", {})
        assert guard.main() == 1
        (tmp_path / "unload.py").write_text(
            "async def unload(keeper):\n    await keeper.async_flush()\n", encoding="utf-8"
        )
        assert guard.main() == 0


class TestLateImportGuardSeesIndirectCycles:
    """The guard saw only direct back-imports and missed `from . import
    name`, so a cycle through 33 modules with one helper in `__init__`
    as its hub looked like late imports without a reason (independent
    review, 28.11.)."""

    def test_a_cycle_through_a_third_module_is_a_cycle(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_late_imports")
        (tmp_path / "alpha.py").write_text(
            "def work():\n    from .beta import helper  # noqa: PLC0415\n    return helper()\n",
            encoding="utf-8",
        )
        (tmp_path / "beta.py").write_text("from .gamma import x\n\n\ndef helper():\n    return x\n", encoding="utf-8")
        (tmp_path / "gamma.py").write_text("from .alpha import work\n\nx = 1\n", encoding="utf-8")
        monkeypatch.setattr(guard, "PACKAGE", tmp_path)
        monkeypatch.setattr(guard, "NON_CYCLE_REASONS", {})
        assert guard.main() == 0

    def test_an_import_from_the_package_is_an_import_of_init(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_late_imports")
        (tmp_path / "__init__.py").write_text("from .alpha import work\n\n\ndef helper():\n    return 1\n", encoding="utf-8")
        (tmp_path / "alpha.py").write_text(
            "def work():\n    from . import helper  # noqa: PLC0415\n    return helper()\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(guard, "PACKAGE", tmp_path)
        monkeypatch.setattr(guard, "NON_CYCLE_REASONS", {})
        assert guard.main() == 0
        (tmp_path / "__init__.py").write_text("def helper():\n    return 1\n", encoding="utf-8")
        assert guard.main() == 1


class TestServiceSchemaGuard:
    """A field documented in services.yaml but absent from the schema.

    The worst of the three ways a service field can break: HA renders it,
    the user fills it in, and validation refuses the call before any of
    our code runs — on a field we documented ourselves. It has happened
    three times, most recently `clean_zone` missing three at once
    (@theChef613).
    """

    def _tree(self, tmp_path: Path, *, schema_has_field: bool) -> Path:
        component = tmp_path / "roomba_plus"
        component.mkdir()
        (component / "services.yaml").write_text(
            "clean_room:\n"
            "  fields:\n"
            "    room_id:\n"
            "      required: true\n"
            "    two_pass:\n"
            "      required: false\n",
            encoding="utf-8",
        )
        felder = '"room_id": cv.string'
        if schema_has_field:
            felder += ', "two_pass": cv.boolean'
        (component / "services.py").write_text(
            "import voluptuous as vol\n"
            "import homeassistant.helpers.config_validation as cv\n"
            "\n"
            f"SCHEMA = vol.Schema({{{felder}}})\n"
            "\n"
            "def setup(hass):\n"
            '    hass.services.async_register("roomba_plus", "clean_room",\n'
            "                                 handler, schema=SCHEMA)\n",
            encoding="utf-8",
        )
        (component / "const.py").write_text("DOMAIN = 'roomba_plus'\n", encoding="utf-8")
        return component

    def test_it_reports_a_documented_field_the_schema_rejects(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_service_schemas")
        component = self._tree(tmp_path, schema_has_field=False)
        monkeypatch.setattr(guard, "COMPONENT", component)
        monkeypatch.setattr(guard, "SERVICES_YAML", component / "services.yaml")
        monkeypatch.setattr(
            guard, "REGISTERING_MODULES", [component / "services.py"]
        )

        assert guard.main() == 1

    def test_it_passes_when_the_schema_accepts_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_service_schemas")
        component = self._tree(tmp_path, schema_has_field=True)
        monkeypatch.setattr(guard, "COMPONENT", component)
        monkeypatch.setattr(guard, "SERVICES_YAML", component / "services.yaml")
        monkeypatch.setattr(
            guard, "REGISTERING_MODULES", [component / "services.py"]
        )

        assert guard.main() == 0

    def test_it_reads_names_built_in_a_loop(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The reset actions are registered as f"reset_{part}" in a loop;
        the guard reported them as unreadable (4.6.0)."""
        guard = _load("check_service_schemas")
        component = tmp_path / "roomba_plus"
        component.mkdir()
        (component / "services.yaml").write_text(
            "reset_filter:\n  fields:\n    entity_id:\n      required: true\n"
            "reset_brush:\n  fields:\n    entity_id:\n      required: true\n",
            encoding="utf-8",
        )
        (component / "services.py").write_text(
            "import voluptuous as vol\n"
            "SCHEMA = vol.Schema({'entity_id': str})\n"
            "def setup(hass):\n"
            "    for _part in ('filter', 'brush'):\n"
            "        svc = f'reset_{_part}'\n"
            "        register_guarded(hass, 'roomba_plus', svc, handler, schema=SCHEMA)\n",
            encoding="utf-8",
        )
        (component / "const.py").write_text("DOMAIN = 'roomba_plus'\n", encoding="utf-8")
        monkeypatch.setattr(guard, "COMPONENT", component)
        monkeypatch.setattr(guard, "SERVICES_YAML", component / "services.yaml")
        monkeypatch.setattr(guard, "REGISTERING_MODULES", [component / "services.py"])

        assert guard.main() == 0


# ── formerly tests/test_guard_coverage_script.py ────────────────────────────────
#
# scripts/check_coverage_per_module.py -- the CI gate for 95 % per module.
#
# The rounded terminal report once let three modules through that were
# short (94.57 % prints as 95 %). The gate counts lines itself.

coverage_guard = _load("check_coverage_per_module")


def _xml(tmp_path, modules):
    classes = []
    for name, covered, total in modules:
        lines = "".join(f'<line number="{i}" hits="{1 if i <= covered else 0}"/>' for i in range(1, total + 1))
        classes.append(f'<class filename="{name}" branch-rate="0.5"><lines>{lines}</lines></class>')
    p = tmp_path / "coverage.xml"
    p.write_text(f'<coverage><packages><package><classes>{"".join(classes)}</classes>'
                 f'</package></packages></coverage>')
    return p


def test_a_module_the_rounded_report_shows_as_95_fails(tmp_path, capsys):
    """1893 of 2000 lines is 94.65 %: printed as 95 %, still short."""
    path = _xml(tmp_path, [("ok.py", 100, 100), ("short.py", 1893, 2000)])
    assert coverage_guard.main(["x", str(path)]) == 1
    out = capsys.readouterr().out
    assert "short.py" in out and "7 more line(s)" in out


def test_exactly_95_passes(tmp_path):
    assert coverage_guard.main(["x", str(_xml(tmp_path, [("edge.py", 95, 100)]))]) == 0


def test_a_missing_report_fails_when_named_and_passes_when_not(tmp_path, monkeypatch):
    assert coverage_guard.main(["x", str(tmp_path / "nope.xml")]) == 1
    monkeypatch.chdir(tmp_path)
    assert coverage_guard.main(["x"]) == 0


# ── a guard that skips in CI checks nothing ──────────────────────────────

class TestAMissingLibraryFailsInCI:
    """check_client_attributes and check_vendor_value_tables ran in a CI job
    that installed neither library. Both skipped and exited 0, so in CI
    they never checked anything. With CI set, a missing library now fails
    them; locally it still skips."""

    @pytest.mark.parametrize("script,blocked", [
        ("check_client_attributes", "roombapy"),
        ("check_vendor_value_tables", "roombapy_prime.vendor_reference"),
    ])
    def test_skips_locally_fails_in_ci(self, monkeypatch, script, blocked):
        guard = _load(script)
        monkeypatch.setitem(sys.modules, blocked, None)   # makes the import raise ImportError
        monkeypatch.delenv("CI", raising=False)
        assert guard.main() == 0
        monkeypatch.setenv("CI", "true")
        assert guard.main() == 1


# ── vendor values left out on purpose ───────────────────────────────────

class TestNotOfferedValues:
    """4.3.4: app 3.2.0 added `HeatType.deepHeat` and
    `ReturnByMode.smartMode`, which the app offers on no screen. They are
    left out of the pickers with a reason, and a reason that no longer
    applies is reported."""

    def test_the_real_tables_pass(self):
        guard = _load("check_vendor_value_tables")
        assert guard.main() == 0

    def test_without_the_reason_the_new_value_fails(self, monkeypatch, capsys):
        from custom_components.roomba_plus import select_prime

        guard = _load("check_vendor_value_tables")
        monkeypatch.setattr(select_prime, "VENDOR_VALUES_NOT_OFFERED", {})
        assert guard.main() == 1
        assert "only vendor: ['103']" in capsys.readouterr().err

    def test_a_stale_reason_fails(self, monkeypatch, capsys):
        from custom_components.roomba_plus import select_prime

        guard = _load("check_vendor_value_tables")
        stale = dict(select_prime.VENDOR_VALUES_NOT_OFFERED)
        stale["PAD_WASH_HEAT_LEVELS"] = {2: "offered after all"}
        monkeypatch.setattr(select_prime, "VENDOR_VALUES_NOT_OFFERED", stale)
        assert guard.main() == 1
        assert "stale" in capsys.readouterr().err


class TestSilentExceptGuard:
    """Seven silent broad handlers in the mission path until 4.7.0b1; a
    failure there was invisible in a log and in a replay alike."""

    def _module(self, tmp_path: Path, body: str) -> Path:
        (tmp_path / "keeper.py").write_text(
            "def keep(x):\n    try:\n        return int(x)\n" + body, encoding="utf-8",
        )
        return tmp_path

    def test_it_reports_a_new_silent_broad_except(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_silent_excepts")
        monkeypatch.setattr(guard, "PACKAGE", self._module(
            tmp_path, "    except Exception:\n        return None\n"))
        monkeypatch.setattr(guard, "KNOWN", {})
        assert guard.main() == 1

    def test_a_logged_or_narrow_except_passes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_silent_excepts")
        monkeypatch.setattr(guard, "PACKAGE", self._module(
            tmp_path,
            "    except (TypeError, ValueError):\n        return None\n"
            "    except Exception:\n        log.debug('x', exc_info=True)\n",
        ))
        monkeypatch.setattr(guard, "KNOWN", {})
        assert guard.main() == 0

    def test_a_count_that_went_down_must_be_lowered(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_silent_excepts")
        monkeypatch.setattr(guard, "PACKAGE", self._module(
            tmp_path, "    except ValueError:\n        return None\n"))
        monkeypatch.setattr(guard, "KNOWN", {"keeper.py": 1})
        assert guard.main() == 1



class TestFunctionSizeGuard:
    """46 functions had 100 code lines or more (#352)."""

    @staticmethod
    def _run(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int,
        extra: str = "", known: tuple[int, int] = (0, 0),
    ) -> int:
        guard = _load("check_function_size")
        # The line of the `def` counts too.
        (tmp_path / "keeper.py").write_text(
            "def keep(x):\n" + extra + "    x += 1\n" * (code - 1), encoding="utf-8",
        )
        monkeypatch.setattr(guard, "PACKAGE", tmp_path)
        monkeypatch.setattr(
            guard, "KNOWN", {"keeper.py": guard.Counts(*known)} if any(known) else {})
        return guard.main()

    @pytest.mark.parametrize(("code", "known", "result"), [
        (99, (0, 0), 0), (100, (0, 0), 1), (100, (1, 0), 0),
        (200, (1, 0), 1), (200, (1, 1), 0),
        (199, (1, 1), 1), (99, (1, 0), 1),
    ])
    def test_the_counts_may_only_go_down(
        self, tmp_path, monkeypatch, code, known, result
    ) -> None:
        assert self._run(tmp_path, monkeypatch, code, known=known) == result

    def test_comments_and_docstring_do_not_count(self, tmp_path, monkeypatch) -> None:
        extra = '    """Keep.\n\n    More.\n    """\n' + "    # why\n\n" * 50
        assert self._run(tmp_path, monkeypatch, 99, extra) == 0


class TestLongCommentGuard:
    """Two fifths of the integration's lines were comments and docstrings (#352)."""

    @pytest.mark.parametrize(("text", "known", "result"), [
        ("# why\n" * 3 + "x = 1\n", (0, 0), 0),
        ("# why\n" * 4 + "x = 1\n", (0, 0), 1),
        ("# why\n" * 4 + "x = 1\n", (1, 0), 0),
        ("x = 1\n", (1, 0), 1),
        # Two short ones, and comments behind code, are no long one.
        ("# why\n" * 3 + "x = 1\n" + "# why\n" * 3, (0, 0), 0),
        ("x = 1  # why\n" * 5, (0, 0), 0),
        ('"""Keep.\n' + "\n" * 18 + '"""\n', (0, 0), 0),
        ('"""Keep.\n' + "\n" * 19 + '"""\n', (0, 0), 1),
        ('"""Keep.\n' + "\n" * 19 + '"""\n', (0, 1), 0),
    ])
    def test_the_counts_may_only_go_down(
        self, tmp_path, monkeypatch, text, known, result
    ) -> None:
        guard = _load("check_long_comments")
        (tmp_path / "keeper.py").write_text(text, encoding="utf-8")
        monkeypatch.setattr(guard, "PACKAGE", tmp_path)
        monkeypatch.setattr(
            guard, "KNOWN", {"keeper.py": guard.Counts(*known)} if any(known) else {})
        assert guard.main() == result


class TestDocPointerGuard:
    """A comment points to a rule, the rule names the function."""

    @pytest.mark.parametrize(("comment", "code", "result"), [
        ("docs/development/keep.md#a-rule", "`keep` in `keeper.py`", 0),
        ("docs/development/keep.md", "`Box.keep`", 0),
        ("docs/development/keep.md#another-rule", "`keep`", 1),
        ("docs/development/gone.md", "`keep`", 1),
        ("docs/development/keep.md", "`gone` in `keeper.py`", 1),
        ("docs/development/keep.md", "`keep` in `gone.py`", 1),
        ("docs/development/keep.md", "`keep`, seen in `gone.json`", 1),
        ("docs/development/keep.md", "`keep`.\n\n## Before you change something\n\n| `TestKeep` |", 0),
        ("docs/development/keep.md", "`keep`.\n\n## Before you change something\n\n| `TestGone` |", 1),
    ])
    def test_neither_side_leads_nowhere(
        self, tmp_path, monkeypatch, comment, code, result
    ) -> None:
        guard = _load("check_doc_pointers")
        package = tmp_path / "custom_components" / "roomba_plus"
        pages = tmp_path / "docs" / "development"
        package.mkdir(parents=True)
        pages.mkdir(parents=True)
        (tmp_path / "tests").mkdir()
        (tmp_path / "tests" / "test_keeper.py").write_text("class TestKeep: ...\n", encoding="utf-8")
        (package / "keeper.py").write_text(
            f"class Box:\n    # Why: {comment}\n    def keep(self): ...\n", encoding="utf-8")
        (pages / "keep.md").write_text(
            f"# Keep\n\n## A rule\n\nWhy.\n\n**Code:** {code}.\n", encoding="utf-8")
        monkeypatch.setattr(guard, "ROOT", tmp_path)
        assert guard.main() == result


class TestSourceTestGuard:
    """23 of 34 faults put into diagnostics and maintenance were noticed
    only by tests that search the source for a line (#352)."""

    @staticmethod
    def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, known: int = 0) -> int:
        guard = _load("check_source_tests")
        (tmp_path / "test_keeper.py").write_text(text, encoding="utf-8")
        monkeypatch.setattr(guard, "TESTS", tmp_path)
        monkeypatch.setattr(guard, "KNOWN", {"test_keeper.py": known} if known else {})
        return guard.main()

    @pytest.mark.parametrize("text", [
        "def test_a():\n    assert 'x' in inspect.getsource(keep)\n",
        "def test_a():\n    assert 'x' in Path('keeper.py').read_text()\n",
        "def test_a():\n    assert 'x' in Path(keeper.__file__).read_text()\n",
        "SRC = getsource(keep)\nclass TestA:\n    def test_a(self):\n        assert 'x' in SRC\n",
        "def _tree(p):\n    return ast.parse(p)\ndef _calls():\n    return _tree(1)\n"
        "@pytest.fixture\ndef calls():\n    return _calls()\n"
        "def test_a(calls):\n    assert calls\n",
    ])
    def test_it_reports_a_test_that_reads_source(self, tmp_path, monkeypatch, text) -> None:
        assert self._run(tmp_path, monkeypatch, text) == 1
        assert self._run(tmp_path, monkeypatch, text, known=1) == 0
        assert self._run(tmp_path, monkeypatch, text, known=2) == 1

    def test_reading_a_recording_passes(self, tmp_path, monkeypatch) -> None:
        text = "def test_a():\n    assert json.loads(Path('mission.json').read_text())\n"
        assert self._run(tmp_path, monkeypatch, text) == 0


class TestRuntimeDataIsReadByItsFields:
    """`getattr` makes a misspelt field an empty value (#352)."""

    @staticmethod
    def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, line: str, known: int = 0) -> int:
        guard = _load("check_runtime_data_reads")
        (tmp_path / "keeper.py").write_text(f"def f(entry, data):\n    return {line}\n")
        monkeypatch.setattr(guard, "PACKAGE", tmp_path)
        monkeypatch.setattr(guard, "KNOWN", {"keeper.py": known} if known else {})
        monkeypatch.setattr(guard, "KNOWN_FIELDS", {})
        return guard.main()

    def test_it_reports_a_store_read_under_any_variable_name(self, tmp_path, monkeypatch) -> None:
        (tmp_path / "grid_store.py").write_text(
            "class GridStore:\n    def __init__(self):\n        self.cells = {}\n"
        )
        assert self._run(tmp_path, monkeypatch, 'getattr(entry, "cells", None)') == 1
        assert self._run(tmp_path, monkeypatch, 'getattr(entry, "colour", None)') == 0

    def test_it_reports_an_object_that_asks_itself(self, tmp_path, monkeypatch) -> None:
        assert self._run(tmp_path, monkeypatch, 'getattr(self, "colour", None)') == 1
        assert self._run(tmp_path, monkeypatch, 'getattr(self, f"{entry}_colour", None)') == 0

    @pytest.mark.parametrize("line", [
        'getattr(data, "mission_store", None)',
        'getattr(entry.runtime_data, "mission_store", None)',
        'getattr(loaded_data(entry), "mission_store", None)',
        'getattr(entry, "runtime_data", None)',
    ])
    def test_it_reports_a_read_with_getattr(self, tmp_path, monkeypatch, line) -> None:
        assert self._run(tmp_path, monkeypatch, line) == 1
        assert self._run(tmp_path, monkeypatch, line, known=1) == 0

    def test_a_field_passes_and_a_lower_count_must_be_written_down(self, tmp_path, monkeypatch) -> None:
        assert self._run(tmp_path, monkeypatch, "data.mission_store") == 0
        assert self._run(tmp_path, monkeypatch, "data.mission_store", known=1) == 1


class TestTheMutationProbeStillApplies:
    """scripts/mutation_probe.py runs outside CI (4.7-3); this keeps it
    from rotting: a refactor that removes a mutation's source has to
    bring the mutation along."""

    def test_every_mutation_finds_its_source_once(self) -> None:
        probe = _load("mutation_probe")
        stale = {m.key: probe.applies(m) for m in probe.MUTATIONS if probe.applies(m) != 1}
        assert stale == {}

    def test_every_mutation_names_test_files_that_exist(self) -> None:
        probe = _load("mutation_probe")
        missing = [
            (m.key, t) for m in probe.MUTATIONS for t in m.tests
            if not (probe.ROOT / t).is_file()
        ]
        assert missing == []

    def test_keys_are_unique(self) -> None:
        probe = _load("mutation_probe")
        keys = [m.key for m in probe.MUTATIONS]
        assert len(keys) == len(set(keys))


class TestCapabilityReadsGuard:
    """4.7-4: is_mop asked where is_braava was meant fourteen times; since
    capabilities.py decides, nothing else may call the predicates."""

    def _package(self, tmp_path: Path, body: str) -> Path:
        (tmp_path / "keeper.py").write_text(body, encoding="utf-8")
        return tmp_path

    def test_a_predicate_called_outside_capabilities_is_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_capability_reads")
        monkeypatch.setattr(guard, "PACKAGE", self._package(
            tmp_path, "def f(state):\n    return is_mop(state)\n"))
        monkeypatch.setattr(guard, "KNOWN", {})
        assert guard.main() == 1

    def test_a_new_generation_branch_is_reported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_capability_reads")
        monkeypatch.setattr(guard, "PACKAGE", self._package(
            tmp_path,
            "def f(data, sku):\n    if data.prime_robot is None:\n        return sku[0]\n",
        ))
        monkeypatch.setattr(guard, "KNOWN", {})
        assert len(guard.problems(guard.PACKAGE)) == 1
        monkeypatch.setattr(guard, "KNOWN", {"keeper.py": 2})
        assert guard.main() == 0

    def test_asking_capabilities_passes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        guard = _load("check_capability_reads")
        monkeypatch.setattr(guard, "PACKAGE", self._package(
            tmp_path, "def f(entry):\n    return capabilities.of(entry).is_braava\n"))
        monkeypatch.setattr(guard, "KNOWN", {})
        assert guard.main() == 0


class TestGenerationParity:
    """Twenty modules branch on CLOUD_ONLY and nearly all return early
    from the Prime side. Anything added to the Classic path afterwards is
    not inherited, and nothing flagged it.

    Five gaps of that shape shipped in one session. On its first run this
    check found a sixth: services were never removed when the last entry
    was a Prime robot, so uninstalling left eighteen registered actions
    pointing at nothing."""

    def test_every_deliberate_difference_has_a_reason(self):
        """An entry without a reason is how an unexamined gap gets
        silenced. "Not needed" is what somebody writes while overlooking
        a real one."""
        module = _load("check_generation_parity")

        for key, entries in module.DELIBERATE.items():
            for call, reason in entries.items():
                assert len(reason) > 20, f"{key}::{call} has no real reason"

    def test_platform_setups_are_skipped(self):
        """A platform's async_setup_entry exists to create different
        entities per generation. Reporting that difference is noise --
        89 of the first run's 141 findings were exactly that."""
        module = _load("check_generation_parity")

        assert module._difference_expected("async_setup_entry")
        assert not module._difference_expected("async_unload_entry")


class TestRequestBudget:
    """Two bugs came from asking what an entity costs per day, not from
    anything failing: schedule switches at roughly 8,600 cloud requests a
    day, and a duplicated map-metadata call per refresh.

    Both were functionally correct and every test passed."""

    def test_polling_exceptions_state_a_number(self):
        """An exception is a claim that the cost is acceptable. That
        claim needs the interval and the resulting daily figure, not "it
        is fine"."""
        module = _load("check_request_budget")

        for key, reason in module._POLLING_EXCEPTIONS.items():
            assert any(c.isdigit() for c in reason), f"{key} states no figure"

    def test_it_follows_one_hop_into_helpers(self):
        """THE thing that made it useful. The schedule switch's
        async_update does not call the cloud directly -- it calls
        async_read_schedule_containers(), which does. Looking only at the
        method body reported the entity as free."""
        module = _load("check_request_budget")

        tree = ast.parse(
            "async def wrapper(robot):\n"
            "    return await robot.get_schedules('h')\n"
        )

        assert "wrapper" in module._cloud_wrappers(tree)


class TestAssumedInventory:
    """4,564 tests pass. That says nothing about how many assert a fact
    and how many preserve a guess.

    `assert call.body_json == {"assetId": "BLID123"}` was green for
    months on a wire key nobody had confirmed. The real key is
    `robot_id`. The test made the assumption harder to question, because
    questioning it meant arguing with a green test."""

    def test_the_repository_passes(self):
        result = subprocess.run(
            [sys.executable, str(_SCRIPTS / "list_assumed_tests.py")],
            capture_output=True, text=True, check=False,
        )

        assert result.returncode == 0, result.stdout

    def test_the_marker_is_registered(self):
        """An unregistered marker is silently ignored by pytest, which
        would make the whole convention decorative."""
        content = (_SCRIPTS.parent / "pyproject.toml").read_text(encoding="utf-8")

        assert "assumed(reason)" in content

    def test_an_empty_inventory_is_a_valid_state(self):
        """An earlier version of this test required at least one marked
        test, on the grounds that an empty inventory meant an unused
        convention.

        It failed the day the last assumption was confirmed: a tester's
        capture settled the padWetness spelling, the marker came off, and
        a guard that was supposed to encourage honesty started demanding
        that something stay uncertain.

        The inventory being empty is the goal, not a fault."""
        result = subprocess.run(
            [sys.executable, str(_SCRIPTS / "list_assumed_tests.py")],
            capture_output=True, text=True, check=False,
        )

        assert result.returncode == 0


class TestTheNeverFilledGuardWorks:
    """A guard that cannot catch the thing it was written for is worse
    than no guard, so it is checked against the real cases.

    All four came from users in one day, and all four passed the suite:
    `cleaned_in_room`, `_zone_polygons`, `prime_map_versions` and
    `last_known_map_id`.
    """

    @staticmethod
    def _scan(source):
        module = _load("check_never_filled")

        cls = next(
            node for node in ast.walk(ast.parse(source))
            if isinstance(node, ast.ClassDef)
        )
        return module._scan_class(cls)

    def test_it_catches_the_real_case(self) -> None:
        """`_zone_polygons` as it stood: initialised empty, read by
        three passes, assigned nowhere."""
        assert self._scan(
            "class Image:\n"
            "    def __init__(self):\n"
            "        self._zone_polygons: dict = {}\n"
            "    def draw(self):\n"
            "        for ring in self._zone_polygons.values():\n"
            "            pass\n"
        ) == ["_zone_polygons"]

    def test_a_later_assignment_clears_it(self) -> None:
        assert self._scan(
            "class Image:\n"
            "    def __init__(self):\n"
            "        self._zone_polygons: dict = {}\n"
            "    def load(self, plan):\n"
            "        self._zone_polygons = dict(plan.zones or {})\n"
        ) == []

    def test_item_assignment_counts_as_filling(self) -> None:
        """`self._map[key] = value` is how several of these are
        populated, and calling it unfilled would make the guard noise."""
        assert self._scan(
            "class A:\n"
            "    def __init__(self):\n"
            "        self._m: dict = {}\n"
            "    def set(self, k, v):\n"
            "        self._m[str(k)] = v\n"
        ) == []

    def test_a_mutating_call_counts_too(self) -> None:
        assert self._scan(
            "class B:\n"
            "    def __init__(self):\n"
            "        self._m: dict = {}\n"
            "    def add(self, k, v):\n"
            "        self._m.setdefault(k, v)\n"
        ) == []


class TestTheGuardCoversClosuresToo:
    """The most damaging of the four was not an attribute at all.

    `cleaned_in_room` was a local in a callback factory, declared
    `nonlocal` in the inner handler, read in the room-advance condition,
    and assigned `False` -- and nothing else, anywhere. An
    attribute-only scan cannot see that, and the first version of this
    guard claimed the case while missing it entirely.

    THE SCAN IS PER OUTER FUNCTION. Sibling closures share these: one
    sets a handle, another clears it. Reading each separately sees one
    value in both and calls a working variable dead -- which the first
    attempt did, on two real ones.
    """

    @staticmethod
    def _scan(source):
        module = _load("check_never_filled")

        found = []
        for node in ast.parse(source).body:
            if isinstance(node, ast.FunctionDef):
                found += module._scan_closure(node)
        return found

    def test_it_catches_a_flag_only_ever_set_false(self) -> None:
        assert self._scan(
            "def factory(entry):\n"
            "    cleaned_in_room = False\n"
            "    def handler(msg):\n"
            "        nonlocal cleaned_in_room\n"
            "        if returned and cleaned_in_room:\n"
            "            advance()\n"
            "            cleaned_in_room = False\n"
            "    return handler\n"
        ) == ["cleaned_in_room"]

    def test_a_flag_set_both_ways_is_clean(self) -> None:
        assert self._scan(
            "def factory(entry):\n"
            "    cleaned_in_room = False\n"
            "    def handler(msg):\n"
            "        nonlocal cleaned_in_room\n"
            "        if working:\n"
            "            cleaned_in_room = True\n"
            "        if returned and cleaned_in_room:\n"
            "            cleaned_in_room = False\n"
            "    return handler\n"
        ) == []

    def test_siblings_sharing_a_variable_are_not_flagged(self) -> None:
        """One closure sets the handle, another clears it. Both are
        needed and neither is dead."""
        assert self._scan(
            "def outer(hass):\n"
            "    handle = None\n"
            "    def cancel():\n"
            "        nonlocal handle\n"
            "        handle = None\n"
            "    def attempt():\n"
            "        nonlocal handle\n"
            "        handle = later(hass, 5, cancel)\n"
            "    return cancel, attempt\n"
        ) == []


def test_the_parse_cache_is_scoped_to_our_own_calls() -> None:
    """Our calls share a tree; a call from anywhere else gets its own.
    pytest and coverage.py parse sources too, and pytest's assertion
    rewriter changes its tree in place."""
    source = "x = 1  # the parse cache is scoped\n"
    assert ast.parse(source) is ast.parse(source)
    elsewhere = {"__name__": "elsewhere"}
    exec(compile("import ast\ndef p(s): return ast.parse(s)", "/elsewhere/mod.py", "exec"), elsewhere)
    assert elsewhere["p"](source) is not elsewhere["p"](source)


@pytest.mark.parametrize(
    "change",
    [
        "tree.body[0].targets[0].id = 'y'",               # a field
        "tree.body[0].lineno = 99",                        # a position
        "tree.body[0].value.parent = tree.body[0]",        # an added attribute
        "tree.body.append(ast.Pass())",                    # a list changed in place
    ],
)
def test_a_changed_cached_tree_is_found(change: str) -> None:
    """Counter-check for the session check in conftest.py. The tree is
    taken out of the cache afterwards, or the check would fail the run
    it is part of."""
    import uuid

    from tests import conftest

    source = f"x = 1  # {uuid.uuid4()}\n"
    tree = ast.parse(source)
    try:
        assert conftest._changed_cached_trees([source]) == []
        exec(change, {"tree": tree, "ast": ast})
        assert conftest._changed_cached_trees([source]) == [source.strip()[:80]]
    finally:
        del conftest._PARSED_TREES[source]
        del conftest._FINGERPRINTS[source]


class TestTheRulesOfThePackage:
    """scripts/check_package_rules.py: each rule finds the fault it was
    written for and leaves the correct form alone."""

    @staticmethod
    def _found(rule: str, **modules: str) -> list[str]:
        guard = _load("check_package_rules")
        return getattr(guard, rule)({f"{name}.py": ast.parse(text) for name, text in modules.items()})

    LONG = "def {name}(a):\n    '{name}'\n" + "".join(f"    a = a + {n}\n" for n in range(12)) + "    return a\n"

    @pytest.mark.parametrize(("rule", "fault", "correct"), [
        ("store_privates", "x = data.mission_store._records\n", "x = self._records\n"),
        ("success_after_the_risk",
         "async def f():\n    try:\n        record_success('a')\n        await g()\n    except E:\n        pass\n",
         "async def f():\n    try:\n        await g()\n        record_success('a')\n    except E:\n        pass\n"),
        ("both_outcomes_recorded", "record_failure('a', e)\n", "record_failure('a', e)\nrecord_success('a')\n"),
        ("both_outcomes_recorded", "record_success('a')\n", ""),
        ("timestamps_catch_overflow",
         "try:\n    datetime.fromtimestamp(x)\nexcept (ValueError, OSError):\n    pass\n",
         "try:\n    datetime.fromtimestamp(x)\nexcept (ValueError, OverflowError):\n    pass\n"),
        # The migration to schema 21, as it stood.
        ("empty_text_is_not_none",
         "def step(ids):\n    for i in ids:\n        new = ''\n        if new is None and i:\n            new = i\n",
         "def step(ids):\n    for i in ids:\n        new = ''\n        if not new and i:\n            new = i\n"),
        ("warnings_name_their_cause",
         "try:\n    f()\nexcept Exception:\n    _LOGGER.warning('failed')\n",
         "try:\n    f()\nexcept Exception:\n    _LOGGER.warning('failed', exc_info=True)\n"),
        ("defined_once", "def _slug(name):\n    return name\n", "def slugs(name):\n    return name\n"),
        ("no_copied_functions", LONG.format(name="a") + LONG.format(name="b"), LONG.format(name="a")),
        ("no_test_hides_another", "class TestA:\n    pass\nclass TestA:\n    pass\n", "class TestA:\n    pass\n"),
        ("no_import_through_init", "from custom_components.roomba_plus import __init__ as module\n",
         "import custom_components.roomba_plus as module\n"),
        ("no_import_through_init", "from custom_components.roomba_plus.__init__ import _seed\n",
         "from custom_components.roomba_plus import _seed\n"),
        ("no_import_through_init", "patch('custom_components.roomba_plus.__init__.state')\n",
         "patch('custom_components.roomba_plus.state')\n"),
        ("battery_contact_in_one_place", "data.was_charging = True\n", "x = data.was_charging\n"),
        ("battery_contact_in_one_place", "data.charge_cycle_peaks.append(1)\n", "data.peaks.append(1)\n"),
        ("phases_in_const", "_DOCK_PHASES = frozenset({'charge'})\n", "_DOCK_PHASES = DOCKED_PHASES\n"),
        ("phases_in_const", "if phase in {'evac', 'run', 'hmMidMsn'}:\n    pass\n", "if phase in {'evac', 'run'}:\n    pass\n"),
        ("hours_through_the_helper", "h = (state.get('bbrun') or {}).get('hr')\n", "h = lifetime_hours(state)\n"),
        ("hours_through_the_helper", "h = state['bbrun']['hr']\n", "h = state['bbrun']['min']\n"),
        ("prime_ids_in_prime_classes",
         "class Dock:\n    def __init__(self):\n        self._attr_unique_id = f'{blid}_prime_dock'\n",
         "class PrimeDock:\n    def __init__(self):\n        self._attr_unique_id = f'{blid}_prime_dock'\n"),
        ("tasks_belong_to_the_entry", "self.hass.async_create_task(f())\n", "entry.async_create_task(hass, f())\n"),
        ("calls_with_a_better_form", "hass.loop.call_soon_threadsafe(f)\n", "f()\n"),
        ("calls_with_a_better_form", "registry.async_get_device_by_identifier(i)\n",
         "registry.async_get_device(identifiers={i})\n"),
        ("readers_have_an_entry",
         "class A:\n    def __init__(self, config_entry=None):\n        self._config_entry = config_entry\n"
         "    def f(self):\n        return self._config_entry.title\n",
         "class A:\n    def __init__(self, config_entry):\n        self._config_entry = config_entry\n"
         "class B(A):\n    def f(self):\n        return self._config_entry.title\n"),
        ("writes_that_do_something", "await robot.set_preference('noPP', True)\n",
         "await robot.set_preference('ecoCharge', True)\n"),
        ("writes_that_do_something", "await rest.set_dnd_settings(h, w)\n", "await rest.dnd_settings(h)\n"),
        ("pushed_data_is_not_refreshed",
         "async def f(data):\n    c = data.prime_status_coordinator\n    await c.async_request_refresh()\n",
         "async def f(data):\n    c = data.prime_parts_coordinator\n    await c.async_request_refresh()\n"),
        ("writes_that_do_something", "await robot.set_preference('twoPass', True)\n",
         "await robot.set_preferences({'noAutoPasses': True, 'twoPass': True})\n"),
        ("an_entry_has_no_hass", "x = self._config_entry.hass\n", "x = self.hass\n"),
        ("an_entry_has_no_hass", "x = getattr(entry, 'hass', None)\n", "x = getattr(entity, 'hass', None)\n"),
        # The line that leaked, as it stood.
        ("no_whole_record_in_the_log", "_LOGGER.debug('first_robot=%s', next(iter(robots.values())))\n",
         "_LOGGER.debug('robots=%d', len(robots))\n"),
        ("no_whole_record_in_the_log", "_LOGGER.debug('%s', self.login_result)\n",
         "_LOGGER.debug('%s', self.login_result.reason)\n"),
        ("in_one_place", "v = resolve_user_pmapv_id(state, cloud, pmap)\n", "v = refresh_command_version(entry, pmap)\n"),
        ("in_one_place", "v = cloud.active_user_pmapv_id\n", "v = cloud.regions\n"),
        ("room_names_through_the_helper", "names = {r['id']: r['name'] for r in rooms}\n",
         "names = {r['id']: r['type'] for r in rooms}\n"),
        ("parts_are_reset_to_zero", "client.set_robot_part_counter(blid, part, 5)\n",
         "client.set_robot_part_counter(blid, part, 0)\n"),
        ("promised_answers_are_given",
         "async def handle(call):\n    work()\nregister(D, 'a', handle, supports_response=SupportsResponse.OPTIONAL)\n",
         "async def handle(call):\n    return {}\nregister(D, 'a', handle, supports_response=SupportsResponse.OPTIONAL)\n"),
        ("icons_are_in_icons_json", "class A:\n    _attr_icon = 'mdi:map'\n",
         "class CloudSmartZoneSelect:\n    _attr_icon = 'mdi:map'\n"),
        ("icons_are_in_icons_json", "x = Description(key='a', icon='mdi:map')\n", "x = Description(key='a')\n"),
        ("icons_are_in_icons_json", "class A:\n    def icon(self):\n        return 'mdi:map'\n", ""),
        ("time_spans_are_durations", "x = D(key='a', native_unit_of_measurement=UnitOfTime.HOURS)\n",
         "x = D(key='a', native_unit_of_measurement=UnitOfTime.HOURS, device_class=SensorDeviceClass.DURATION)\n"),
        ("nothing_is_left_over", "def _help():\n    pass\n", "def _help():\n    pass\n_help()\n"),
        ("nothing_is_left_over", "LIMIT = 3\n", "LIMIT = 3\nx = LIMIT\n"),
        ("no_test_changes_a_class", "type(sensor).available = True\n", "sensor.available = True\n"),
        ("clients_have_real_names", "robot = MagicMock()\n", "robot = prime_client()\nhass = MagicMock()\n"),
        ("clients_have_real_names", "entry.runtime_data.roomba = MagicMock()\n", "vacuum = classic_client()\n"),
        ("clients_have_real_names", "Checker(api=AsyncMock())\n", "Checker(api=cloud_client())\n"),
        ("entries_have_real_names", "sensor._config_entry = MagicMock()\n", "entry = make_entry()\n"),
        ("entries_have_real_names", "Checker(entry=MagicMock())\n", "registry_entries = MagicMock()\n"),
        ("entries_have_real_names", "entry.runtime_data = MagicMock()\n", "entry.runtime_data = runtime_data()\n"),
        ("tests_set_what_exists", "entry.runtime_data.vacuum = 1\n",
         "entry.runtime_data.blid = 'a'\nentry.runtime_data.return_value\n"),
        ("runtime_checks_exist", "", "def test_the_stuck_end_recheck_runs_on_the_loop():\n    pass\n"),
    ])
    def test_a_rule_finds_its_fault(self, rule, fault, correct) -> None:
        assert len(self._found(rule, keeper=fault)) == 1
        assert self._found(rule, keeper=correct) == []

    def test_a_site_in_two_modules_is_found(self) -> None:
        both = "record_failure('a', e)\nrecord_success('a')\n"
        assert self._found("both_outcomes_recorded", one=both, two=both) == [
            "site 'a' is used in several modules: ['one.py', 'two.py']"]

    DATA = "class RoombaData:\n    blid: str\n    def is_prime(self): ...\n"

    def test_a_name_the_runtime_data_does_not_have(self) -> None:
        def found(rule, code):
            return self._found(rule, models=self.DATA, keeper=code)

        assert found("runtime_data_has_the_name", "x = entry.runtime_data.bundle\n") == [
            "keeper.py:1: RoombaData has no bundle"]
        assert found("runtime_data_has_the_name", "x = runtime_data.blid, runtime_data.is_prime()\n") == []
        assert found("runtime_data_is_used", "") == ["models.py: RoombaData.blid is used nowhere else"]
        for use in ("x = data.blid\n", "RoombaData(blid='a')\n", "getattr(data, 'blid')\n"):
            assert found("runtime_data_is_used", use) == []

    @pytest.mark.parametrize(("rule", "module", "fault", "correct"), [
        ("positions_through_the_helper", "image", "x = point.get('x')\n", "x = pose_point_to_map_mm(point)\n"),
        ("actions_go_through_the_guard", "services", "hass.services.async_register(DOMAIN, 'a', f)\n",
         "_register(hass, 'a', f)\n"),
        ("platforms_limit_their_calls", "sensor", "", "PARALLEL_UPDATES = 0\n"),
        ("recorded_keys_are_read", "mission_recorder", "REPORTED_KEYS: frozenset = frozenset({'pose'})\n",
         "REPORTED_KEYS: frozenset = frozenset()\n"),
    ])
    def test_a_rule_for_one_module(self, rule, module, fault, correct) -> None:
        assert len(self._found(rule, **{module: fault})) == 1
        assert self._found(rule, **{module: correct}) == []

    def test_a_cloud_call_on_the_robot(self) -> None:
        rest = "class PrimeRest:\n    async def get_favorites(self): ...\n"
        assert self._found("cloud_calls_through_rest", prime_rest=rest, keeper=(
            "await data.prime_robot.get_favorites()\nawait prime_rest(data).get_favorites()\n"
            "await data.prime_robot.connect()\n"
        )) == ["keeper.py:1: use prime_rest() for get_favorites"]

    def test_a_recorded_key_that_is_read(self) -> None:
        kept = "REPORTED_KEYS: frozenset = frozenset({'pose'})\n"
        assert self._found("recorded_keys_are_read", mission_recorder=kept, image="x = state['pose']\n") == []

    def test_a_platform_for_prime_that_is_not_listed(self) -> None:
        branch = "if kind is ConnectionType.CLOUD_ONLY:\n    pass\n"
        assert self._found(
            "prime_platforms_are_listed", sensor=branch, switch=branch, todo=branch, services=branch,
            const="PRIME_PLATFORMS: list = [Platform.SENSOR]\n",
        ) == ["switch.py: has a branch for Prime and is not in PRIME_PLATFORMS"]

    @pytest.mark.parametrize(("source", "found"), [
        ("key = f'roomba_plus_plan_{entry.entry_id}'\n", True),
        ("KEY = 'roomba_plus_plan_{entry_id}'\n", True),
        ("STORAGE_KEY_PREFIX = 'roomba_plus_plan'\n", True),
        ("key = f'roomba_plus_map_{entry_id}'\n", False),
        ("start(f(), name=f'roomba_plus_plan_{entry_id}')\n", False),
    ])
    def test_a_file_that_stays_behind(self, source, found) -> None:
        listed = "_STORAGE_KEYS_TO_REMOVE: list = [('map', 'roomba_plus_map_{entry_id}')]\n"
        assert bool(self._found("stored_files_are_removed", keeper=source, store=listed)) is found

    @pytest.mark.parametrize(("source", "found"), [
        ("def f(n): pass\nasync_track_time_interval(hass, f, t)", True),
        ("@callback\ndef f(n): pass\nasync_track_time_interval(hass, f, t)", False),
        ("async def f(n): pass\nasync_call_later(hass, 5, f)", False),
        ("async_track_time_interval(hass, lambda _: x(), t)", True),
        ("async_track_time_interval(hass, callback(lambda _: x()), t)", False),
        ("def g(): pass\nasync_dispatcher_connect(hass, SIG, g)", True),
        ("class A:\n def h(self, e): pass\n def s(self): self.hass.bus.async_listen('e', self.h)", True),
        ("async_track_time_interval(hass, cb.attr, t)", True),
        ("async_dispatcher_connect(hass, SIG, self.async_write_ha_state)", False),
    ])
    def test_what_is_scheduled_runs_on_the_loop(self, source, found) -> None:
        assert bool(self._found("scheduled_on_the_loop", keeper=source)) is found

    def test_a_finding_fails_the_check(self, tmp_path, monkeypatch, capsys) -> None:
        guard = _load("check_package_rules")
        (tmp_path / "keeper.py").write_text("x = store._records\n")
        (tmp_path / "models.py").write_text("")
        monkeypatch.setattr(guard, "PACKAGE", tmp_path)
        monkeypatch.setattr(guard, "TEST_RULES", ())
        assert guard.main() == 1
        assert "keeper.py:1: ._records" in capsys.readouterr().out


class TestTextsAndIconsFitTheCode:
    """scripts/check_text_use.py, a keeper that does everything right and
    one fault at a time."""

    CODE = {
        "entity.py": "class IRobotEntity:\n    def suggested_object_id(self):\n        return 'x'\n",
        "sensor.py": (
            "class Battery(IRobotEntity):\n    _attr_translation_key = 'battery'\n"
            "def f():\n"
            "    raise HomeAssistantError('x', translation_domain=DOMAIN, translation_key='away',\n"
            "                             translation_placeholders={'name': 'x'})\n"
            "SelectSelectorConfig(options=['a'], translation_key='mode')\n"
        ),
    }
    TEXTS = {
        "entity": {"sensor": {"battery": {"name": "Battery"}}},
        "exceptions": {"away": {"message": "{name} is away"}},
        "selector": {"mode": {"options": {"a": "A"}}},
    }
    ICONS = {"sensor": {"battery": {"default": "mdi:battery"}}}

    def _found(self, *, code=("", ""), more="", texts=None, icons=None) -> list[str]:
        guard = _load("check_text_use")
        sensor = self.CODE["sensor.py"].replace(*code) + more
        return guard.problems(
            {"entity.py": ast.parse(self.CODE["entity.py"]), "sensor.py": ast.parse(sensor)},
            {**self.TEXTS, **(texts or {})}, icons or self.ICONS,
        )

    def test_nothing_is_wrong_with_the_keeper(self) -> None:
        assert self._found() == []

    @pytest.mark.parametrize(("change", "finding"), [
        ({"code": ("translation_domain=DOMAIN, ", "")}, "needs translation_domain=DOMAIN"),
        ({"code": ("=DOMAIN", "=None")}, "needs translation_domain=DOMAIN"),
        ({"more": "def g():\n    raise ServiceValidationError('x', translation_domain=DOMAIN)\n"},
         "ServiceValidationError without a translation_key"),
        ({"more": "def g():\n    raise vol.Invalid('x')\n"}, "vol.Invalid"),
        ({"code": ("{'name': 'x'}", "{'name': 'x', 'id': 'y'}")}, "does not use ['id']"),
        ({"texts": {"exceptions": {"away": {"message": "{name}"}, "gone": {"message": "x"}}}},
         "exceptions.gone is raised nowhere"),
        ({"texts": {"entity": {"sensor": {}}}}, "no name entity.sensor.battery"),
        ({"texts": {"entity": {"sensor": {"battery": {}, "outlived": {}}}}}, "entity.sensor.outlived names no entity"),
        ({"icons": {"sensor": {"battery": {}, "outlived": {}}}}, "entity.sensor.outlived belongs to no entity"),
        ({"icons": {"switch": {}}}, "no icon entity.sensor.battery"),
        ({"code": ("_attr_translation_key", "_attr_name = 'Battery'\n    _attr_translation_key")},
         "_attr_name wins over the translation"),
        ({"code": ("(IRobotEntity)", "(Entity)")}, "no suggested_object_id"),
        ({"code": ("['a']", "['a', 'b']")}, "selector.mode has no label for ['b']"),
        ({"more": "s.SelectOptionDict(value='a', label='A')\n"}, "a fixed label"),
        ({"more": "class F(ConfigFlow):\n    def f(self):\n        self.async_show_form(step_id='link')\n",
          "texts": {"config": {"step": {"link": {"description": "Press {button}"}}}}},
         "the text of config.link uses ['button']"),
        ({"more": "def g(e):\n    raise HomeAssistantError('x', translation_domain=DOMAIN,\n"
                  "        translation_key=cloud_errors.translation_key(e))\n"},
         "the values are not those of the chosen text"),
        ({"more": "menu.append('rooms')\n"}, "the menu entry rooms has no label"),
    ])
    def test_a_fault_is_found(self, change, finding) -> None:
        (found,) = self._found(**change)
        assert finding in found

    @pytest.mark.parametrize("given", ["{'button': 'CLEAN'}", "{CONF_NAME: 'x'}", "self._values()"])
    def test_a_form_that_passes_them_or_cannot_be_followed(self, given) -> None:
        form = ("class F(OptionsFlow):\n    def f(self):\n"
                f"        self.async_show_form(step_id='link', description_placeholders={given})\n")
        texts = {"options": {"step": {"link": {"description": "Press {button}"}}}}
        assert self._found(more=form, texts=texts) == []

    def test_a_text_chosen_at_runtime_counts_as_used(self) -> None:
        raised = ("def g(e):\n    raise HomeAssistantError('x', translation_domain=DOMAIN,\n"
                  "        translation_key=cloud_errors.translation_key(e),\n"
                  "        translation_placeholders=cloud_errors.translation_placeholders(e))\n")
        texts = {"exceptions": {**self.TEXTS["exceptions"], "cloud_locked": {"message": "x"}}}
        assert self._found(more=raised, texts=texts) == []
        assert self._found(texts=texts) == ["strings.json: exceptions.cloud_locked is raised nowhere"]
