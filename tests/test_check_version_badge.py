"""The README badge check reads every version the release workflow accepts."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_version_badge.py"


def _module():
    spec = importlib.util.spec_from_file_location("check_version_badge", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("version", ["4.9.0", "4.9.0a1", "4.9.0b7", "4.9.0rc1", "4.10.12rc10"])
def test_the_badge_pattern_reads_every_release_version(version: str) -> None:
    """release.yml takes a, b and rc pre-releases; a release candidate's
    badge was not found, so the check would have failed its release."""
    badge = f"[![Version](https://img.shields.io/badge/Version-{version}-brightgreen.svg)](x)"

    match = _module().BADGE_PATTERN.search(badge)

    assert match is not None
    assert match.group(1) == version
