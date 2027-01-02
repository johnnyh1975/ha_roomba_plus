#!/usr/bin/env python3
"""Error and repair texts must match the code that shows them (4.9.2).

A wrong or outdated text sends a user the wrong way (#293, #294).
check_translations.py compares the languages with each other; this
compares the texts with the code:

- PLACEHOLDERS. Every `{name}` in an error or repair text is one the
  code passes along at every place that raises it. Home Assistant shows
  a text with a missing one as it is written, braces and all.
- LANGUAGES. A translation uses the same placeholders as strings.json.
- MENU PATHS. A step the text names, `Configure → <entry> → <...>`, is
  one the Configure dialog has, as check_doc_names.py asks of the docs.
  In every language: the path in a translation is the English one's,
  in that language's own labels.

What is built at run time (`translation_key=key`, a placeholders dict
from another function) cannot be read here. Such places are counted and
printed, not passed over in silence.
"""
from __future__ import annotations

import ast
import json
import string
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_doc_names import menu_problems

ROOT = Path(__file__).resolve().parent.parent
CC = ROOT / "custom_components" / "roomba_plus"


#: `_error("key", "English text", placeholder=value)` of a module that raises many.
ERROR_HELPER = "_error"


def placeholders(text: str) -> set[str]:
    return {name for _, name, _, _ in string.Formatter().parse(text) if name}


def _texts(node: Any) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [t for v in node.values() for t in _texts(v)]
    return []


def _strings(expr: ast.expr | None) -> set[str] | None:
    """The string(s) an expression can be, or None if it is built."""
    if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
        return {expr.value}
    if isinstance(expr, ast.IfExp):
        body, other = _strings(expr.body), _strings(expr.orelse)
        return body | other if body and other else None
    return None


def _passed(expr: ast.expr | None) -> set[str] | None:
    """The placeholders a call passes, or None if they are built."""
    if expr is None:
        return set()
    if isinstance(expr, ast.Dict) and all(
        isinstance(k, ast.Constant) and isinstance(k.value, str) for k in expr.keys
    ):
        return {k.value for k in expr.keys if isinstance(k, ast.Constant)}
    return None


def shown_by(source: str) -> list[tuple[int, str, set[str] | None, set[str] | None]]:
    """(line, "exceptions" | "issues", keys, placeholders) of every error
    raised and every repair issue created; None where it is built."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        name = getattr(node.func, "attr", None) or getattr(node.func, "id", "")
        if name == ERROR_HELPER and node.args:
            found.append((node.lineno, "exceptions", _strings(node.args[0]),
                          {kw.arg for kw in node.keywords if kw.arg}))
            continue
        if name == "async_create_issue":
            section = "issues"
        elif name.endswith(("Error", "Failed", "NotReady")):
            section = "exceptions"
        else:
            continue
        given = {kw.arg: kw.value for kw in node.keywords}
        if "translation_key" not in given:
            continue
        found.append((node.lineno, section, _strings(given["translation_key"]),
                      _passed(given.get("translation_placeholders"))))
    return found


def code_problems(texts: dict[str, Any], sources: dict[str, str]) -> tuple[list[str], int]:
    """(problems, places that are built at run time)."""
    found, built = [], 0
    for file, source in sources.items():
        for line, section, keys, passed in shown_by(source):
            if keys is None or passed is None:
                built += 1
            for key in keys or ():
                if key not in texts[section]:
                    found.append(f"{file}:{line}: no text {section}.{key}")
                    continue
                # A fix flow's own steps get theirs from the flow.
                shown = {k: v for k, v in texts[section][key].items() if k != "fix_flow"}
                needed = set().union(*map(placeholders, _texts(shown)))
                if passed is not None and (missing := needed - passed):
                    found.append(
                        f"{file}:{line}: {section}.{key} needs {sorted(missing)}, "
                        "which the code does not pass"
                    )
    return found, built


def language_problems(
    texts: dict[str, Any], other: dict[str, Any], language: str
) -> list[str]:
    found = []
    for section in ("exceptions", "issues"):
        for key, text in texts[section].items():
            ours = [placeholders(t) for t in _texts(text)]
            theirs = [placeholders(t) for t in _texts(other[section].get(key))]
            if set().union(*ours) != set().union(*theirs):
                found.append(f"{language}: {section}.{key} uses other placeholders than strings.json")
    return found


def _labels(texts: dict[str, Any]) -> dict[str, str]:
    """{path in strings.json: label} of the Configure dialog's menus."""
    return {
        f"{step}.{entry}": label
        for step, body in texts["options"]["step"].items()
        for entry, label in (body.get("menu_options") or {}).items()
    }


def menu_path_problems(
    texts: dict[str, Any], others: dict[str, dict[str, Any]]
) -> list[str]:
    found = []
    english = _labels(texts)
    for section in ("exceptions", "issues"):
        for key, body in texts[section].items():
            joined = "\n".join(_texts(body))
            found += [f"{section}.{key}: {p}" for p in menu_problems(joined)]
            named = [k for k, label in english.items() if f"→ {label}" in joined]
            for language, other in others.items():
                labels, theirs = _labels(other), "\n".join(_texts(other[section].get(key)))
                found += [
                    f"{language}: {section}.{key} does not name the menu entry '{labels[k]}'"
                    for k in named if f"→ {labels[k]}" not in theirs
                ]
    return found


def main() -> int:
    texts = json.loads((CC / "strings.json").read_text(encoding="utf-8"))
    others = {
        p.stem: json.loads(p.read_text(encoding="utf-8"))
        for p in sorted((CC / "translations").glob("*.json"))
    }
    found, built = code_problems(
        texts, {p.name: p.read_text(encoding="utf-8") for p in sorted(CC.glob("*.py"))}
    )
    for language, other in others.items():
        found += language_problems(texts, other, language)
    found += menu_path_problems(texts, others)
    if found:
        print(f"::error::{len(found)} error or repair text(s) that do not match the code:")
        for f in found:
            print("    " + f)
        return 1
    print("OK: every error and repair text matches the code that shows it "
          f"({built} places build the key or the placeholders at run time and are not read).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
