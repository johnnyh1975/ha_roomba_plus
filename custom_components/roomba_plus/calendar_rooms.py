"""Room names in the title or description of a calendar event, for which the
dialog has no field. Only names of the map are found, nothing is guessed.

Whole words only, so that "Hall" is not found in "Hallway". Words that fit two
rooms are refused. What was understood is written back into the event.
"""

from __future__ import annotations

import re
import unicodedata


def _normalise(text: str) -> str:
    """Case-folded, without accents, punctuation as spaces."""
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return re.sub(r"[^\w\s]+", " ", stripped.casefold())


def _tokens(text: str) -> list[str]:
    return _normalise(text).split()


class AmbiguousRoomError(ValueError):
    """Two or more rooms fit the same words. Not the same as none, which means to
    clean everywhere.
    """

    def __init__(self, phrase: str, candidates: list[str]) -> None:
        self.phrase = phrase
        self.candidates = candidates
        super().__init__(
            f"'{phrase}' matches more than one room: {', '.join(sorted(candidates))}"
        )


def match_rooms(text: str, room_names: dict[str, str]) -> list[str]:
    """The region ids of the rooms named in `text`, in that order; empty when there
    is none, which means everywhere. Raises AmbiguousRoomError.
    """
    if not text or not room_names:
        return []

    words = _tokens(text)
    if not words:
        return []

    # The longest first, or "Room" would be found in "Living Room".
    candidates = sorted(
        ((rid, _tokens(name)) for rid, name in room_names.items() if name),
        key=lambda item: len(item[1]),
        reverse=True,
    )

    found: list[tuple[int, str]] = []
    consumed: set[int] = set()

    for rid, name_words in candidates:
        if not name_words:
            continue
        span = len(name_words)
        for start in range(len(words) - span + 1):
            if any(i in consumed for i in range(start, start + span)):
                continue
            if words[start:start + span] != name_words:
                continue
            others = [
                other for other, other_words in candidates
                if other != rid and other_words == name_words
            ]
            if others:
                raise AmbiguousRoomError(
                    " ".join(name_words), [rid, *others]
                )
            found.append((start, rid))
            consumed.update(range(start, start + span))
            break

    return [rid for _position, rid in sorted(found)]


def describe_match(
    room_ids: list[str], room_names: dict[str, str]
) -> str:
    """What was understood, for the event; without rooms the text for everywhere."""
    if not room_ids:
        return "Cleans the whole home."
    names = [room_names.get(rid) or rid for rid in room_ids]
    return "Cleans: " + ", ".join(names)
