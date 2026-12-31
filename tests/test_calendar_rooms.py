"""Tests for calendar_rooms.py."""

from __future__ import annotations
import pytest


# ── Malformed input: no crash, no wrong value, and a log line where the code logs ──

class TestCalendarRoomMatching:

    def test_empty_text_or_no_rooms_match_nothing(self):
        from custom_components.roomba_plus.calendar_rooms import match_rooms

        assert match_rooms("", {"1": "Kitchen"}) == []
        assert match_rooms("Kitchen", {}) == []
        assert match_rooms("!!!", {"1": "Kitchen"}) == []

    def test_a_room_with_an_empty_name_is_skipped(self):
        from custom_components.roomba_plus.calendar_rooms import match_rooms

        assert match_rooms("clean kitchen", {"1": "Kitchen", "2": "   "}) == ["1"]

    def test_two_rooms_with_the_same_name_are_ambiguous(self):
        """Refuse rather than guess which of two 'Bedroom' is meant."""
        from custom_components.roomba_plus.calendar_rooms import (
            AmbiguousRoomError,
            match_rooms,
        )

        with pytest.raises(AmbiguousRoomError) as exc:
            match_rooms("clean bedroom", {"1": "Bedroom", "2": "Bedroom"})
        assert exc.value.phrase == "bedroom"
        assert set(exc.value.candidates) == {"1", "2"}
