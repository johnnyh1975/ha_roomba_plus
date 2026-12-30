"""The care guides on GitHub (scripts/build_care_docs.py, 4.5.0)."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

from custom_components.roomba_plus import care_guides as cg

_spec = importlib.util.spec_from_file_location(
    "build_care_docs", Path(__file__).parent.parent / "scripts" / "build_care_docs.py")
build_care_docs = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_care_docs)


class TestTheGuidesOnGitHub:
    """docs/care/ is made from the integration's own texts and drawings by
    scripts/build_care_docs.py. Changed a text and forgot the script: this
    fails."""

    def test_docs_care_is_what_the_script_writes(self):
        files, docs = build_care_docs.build(), build_care_docs.DOCS
        on_disk = {str(p.relative_to(docs)) for p in docs.rglob("*") if p.is_file()}
        assert on_disk == set(files), "run: python scripts/build_care_docs.py"
        stale = [p for p, text in files.items() if (docs / p).read_text(encoding="utf-8") != text]
        assert stale == [], "run: python scripts/build_care_docs.py"

    def test_every_language_and_guide_with_its_drawings(self):
        files = build_care_docs.build()
        for lang in cg.LANGUAGES:
            assert f"{lang}/README.md" in files
            for guide in cg.GUIDES:
                page = files[f"{lang}/{guide}.md"]
                for image in re.findall(r"\]\(\.\./(img/[^)]+)\)", page):
                    assert image in files, (lang, guide, image)

    def test_a_page_names_only_the_robots_it_is_for(self):
        files = build_care_docs.build()
        filters = files["en/clean_filter.md"]
        assert "## Roomba 600 and 700 series\n" in filters and "## Roomba s series\n" in filters
        assert "Braava" not in filters, "a Braava has no filter"
        bag = files["en/replace_bag.md"]
        assert "## " not in bag and "600" not in bag, "the same for every Clean Base robot"
        contacts = files["de/clean_contact.md"]
        assert "## Clean Base: Roomba e, i und j, Combo j · Prime-Roboter und andere Modelle" in contacts
