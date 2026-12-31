"""The cleaning mode in what a user typed into an event, by words of eight languages.

A word for "then" between the two verbs means one after the other, both verbs without it at once.
Why: docs/development/schedules.md#an-event-is-made-from-the-schedule-every-time
"""

from __future__ import annotations

import re
import unicodedata

#: `regions[].params.operatingMode`.
MODE_VACUUM = 2
MODE_MOP = 4
MODE_VACUUM_AND_MOP = 32
MODE_VACUUM_THEN_MOP = 512

#: Words meaning "vacuum". Stems, matched as prefixes, so that "saugen" finds "saugt" too.
_VACUUM = (
    "vacuum", "vacuuming", "hoover",          # en
    "saug", "staubsaug",                      # de
    "aspir",                                  # fr, es, it, pt
    "stofzuig", "zuig",                       # nl
    "odkurz",                                 # pl
)

#: Words meaning "mop".
_MOP = (
    "mop", "mopping", "wet",                  # en
    "wisch", "feucht",                        # de
    "lav", "serpill",                         # fr, it, pt
    "freg", "trape",                          # es
    "dweil",                                  # nl
    "mopow", "mycie",                         # pl
    "esfreg",                                 # pt
)

#: Words meaning "then".
_THEN = (
    "then", "after",                          # en
    "dann", "danach",                         # de
    "puis", "ensuite",                        # fr
    "luego", "despues",                       # es
    "poi", "quindi",                          # it
    "dan", "daarna",                          # nl
    "potem",                                  # pl
    "depois",                                 # pt
)


def _fold(text: str) -> list[str]:
    """Words, casefolded and without accents."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    return [w for w in re.split(r"[^\w]+", plain.casefold()) if w]


def _has(words: list[str], stems: tuple[str, ...]) -> bool:
    return any(word.startswith(stem) for word in words for stem in stems)


def match_mode(text: str) -> int | None:
    """The mode named in `text`, or None: leave the one the schedule has."""
    words = _fold(text)
    if not words:
        return None

    vacuum = _has(words, _VACUUM)
    mop = _has(words, _MOP)
    if vacuum and mop:
        return MODE_VACUUM_THEN_MOP if _has(words, _THEN) else MODE_VACUUM_AND_MOP
    if vacuum:
        return MODE_VACUUM
    if mop:
        return MODE_MOP
    return None
