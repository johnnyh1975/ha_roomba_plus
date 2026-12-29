"""Consolidated domain test file (TEST-REORG).

Merged by the v2.8.x test reorganisation from multiple version-named
test files; see git history for provenance.
"""


from __future__ import annotations



import json
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from unittest.mock import MagicMock
from unittest.mock import patch
import pytest
from custom_components.roomba_plus.mission_archive import MAX_RECORDS
from custom_components.roomba_plus.mission_archive import MissionArchive
from custom_components.roomba_plus.mission_archive import _dedup_by_nmssn
from custom_components.roomba_plus.mission_archive import _extract_rid
from custom_components.roomba_plus.mission_archive import _ts_to_iso
from custom_components.roomba_plus.mission_archive import _wl_floor
from custom_components.roomba_plus.mission_archive import _wl_stability
from custom_components.roomba_plus import mission_archive as ma
from unittest.mock import MagicMock as _MM
from custom_components.roomba_plus import mission_store as ms_mod
from custom_components.roomba_plus.mission_store import MissionStore


FIXTURES = Path(__file__).parent / "fixtures"


def _histories(node: Any) -> list[dict[str, Any]]:
    """Every mission history record with a timeline in a recording."""
    if isinstance(node, list):
        return [r for item in node for r in _histories(item)]
    if not isinstance(node, dict):
        return []
    own = [node] if isinstance(node.get("timeline"), dict) and "chrgs" in node else []
    return own + [r for item in node.values() for r in _histories(item)]


_NOW_TS = int(datetime(2026, 6, 1, 10, 0, 0, tzinfo=UTC).timestamp())
_WL_BARS_STRONG = [0, 0, 10, 80, 10]   # dominant bucket 3 = strong
_WL_BARS_WEAK   = [70, 20, 10,  0,  0]  # dominant bucket 0 = weak


def _raw(
    n_mssn: int = 1,
    done: str = "done",
    done_raw: str = "",
    pause_id: int = 0,
    sqft: float = 300.0,
    run_m: int = 40,
    duration_m: int = 45,
    dirt: int = 5,
    wl_bars: list | None = None,
    wifi_channel: int | None = 6,
    initiator: str = "schedule",
    fin_events: list | None = None,
    upcoming: list | None = None,
    start_time: int | None = None,
) -> dict:
    """Build a minimal raw /missionhistory record."""
    if wl_bars is None:
        wl_bars = _WL_BARS_STRONG
    rec: dict = {
        "nMssn": n_mssn,
        "startTime": start_time or _NOW_TS + n_mssn * 3600,
        "timestamp": (start_time or _NOW_TS + n_mssn * 3600) + duration_m * 60,
        "done": done,
        "done_raw": done_raw,
        "pauseId": pause_id,
        "sqft": sqft,
        "runM": run_m,
        "durationM": duration_m,
        "dirt": dirt,
        "wlBars": wl_bars,
        "wifiChannel": wifi_channel,
        "initiator": initiator,
    }
    timeline: dict = {}
    if upcoming is not None:
        timeline["plan"] = {"upcoming": upcoming, "ordered": True}
    if fin_events is not None:
        timeline["finEvents"] = fin_events
    if timeline:
        rec["timeline"] = timeline
    return rec


def _room_done(rid: str, passes: int = 1, area: float = 150.0) -> dict:
    return {
        "type": "room",
        "room": {"rid": rid, "status": 0, "passCount": passes, "totalArea": area},
    }


def _room_enter(rid: str) -> dict:
    return {"type": "room", "room": {"rid": rid, "status": 1, "passCount": 0}}


def _traversal(src: str = "19", dst: str = "21") -> dict:
    return {"type": "traversal", "traversal": {"srcRid": src, "dstRid": dst}}


def _make_hass() -> MagicMock:
    hass = MagicMock()
    hass.async_add_executor_job = AsyncMock(return_value=None)
    return hass


class TestWlHelpers:
    def test_floor_strong(self):
        assert _wl_floor(_WL_BARS_STRONG) == 3

    def test_floor_weak(self):
        assert _wl_floor(_WL_BARS_WEAK) == 0

    def test_floor_none(self):
        assert _wl_floor(None) is None

    def test_floor_zeros(self):
        assert _wl_floor([0, 0, 0, 0, 0]) is None

    def test_stability_strong(self):
        # dominant bucket = 80/100 = 0.8
        assert _wl_stability(_WL_BARS_STRONG) == 0.8

    def test_stability_none(self):
        assert _wl_stability(None) is None


class TestExtractRid:
    def test_string(self):
        assert _extract_rid("19") == "19"

    def test_dict_rid(self):
        assert _extract_rid({"type": "rid", "rid": "21"}) == "21"

    def test_dict_region_id(self):
        assert _extract_rid({"region_id": "5"}) == "5"

    def test_none(self):
        assert _extract_rid(None) == ""


class TestTsToIso:
    def test_valid(self):
        ts = int(datetime(2026, 6, 1, tzinfo=UTC).timestamp())
        iso = _ts_to_iso(ts)
        assert "2026-06-01" in iso

    def test_none(self):
        assert _ts_to_iso(None) is None

    def test_zero(self):
        assert _ts_to_iso(0) is None


class TestParseDerived:
    def setup_method(self):
        self.archive = MissionArchive()

    def test_basic_fields(self):
        raw = _raw(n_mssn=42, sqft=350.0, dirt=8, wifi_channel=36)
        d = self.archive._parse_derived(raw)
        assert d["nMssn"] == 42
        assert d["sqft"] == 350.0
        assert d["dirt"] == 8
        assert d["wifi_channel"] == 36
        assert d["result"] == "completed"
        assert d["initiator"] == "schedule"

    def test_wl_signals(self):
        raw = _raw(wl_bars=_WL_BARS_STRONG)
        d = self.archive._parse_derived(raw)
        assert d["wl_floor"] == 3
        assert d["wl_stability"] == 0.8

    def test_room_completion(self):
        raw = _raw(fin_events=[
            _room_done("19", passes=2, area=200.0),
            _room_done("21", passes=1, area=120.0),
        ])
        d = self.archive._parse_derived(raw)
        assert "19" in d["rooms_completed"]
        assert d["rooms_completed"]["19"]["passes"] == 2
        assert "21" in d["rooms_completed"]

    def test_room_visits_captures_rid_and_ts(self):
        """v3.2.0 ROOM-ACCESS — every room finEvent's (rid, ts) is kept,
        confirmed against the real PyRoomba r.json schema (see
        MISSIONSTORE_FIELD_REGISTRY.md). The next boundary event's ts
        bounds an earlier room visit's optional ets."""
        raw = _raw(fin_events=[
            {"type": "room", "ts": 1696660084,
             "room": {"rid": "1", "status": 0, "passCount": 1, "totalArea": 174}},
            {"type": "room", "ts": 1696660945,
             "room": {"rid": "2", "status": 0, "passCount": 1, "totalArea": 90}},
        ])
        d = self.archive._parse_derived(raw)
        assert d["room_visits"] == [
            {"rid": "1", "ts": 1696660084, "ets": 1696660945},
            {"rid": "2", "ts": 1696660945},
        ]

    def test_room_visits_retains_valid_ets(self):
        """#349 — retain optional ets when numeric, finite, and >= ts."""
        raw = _raw(fin_events=[
            {"type": "room", "ts": 1797879669, "ets": 1797879919,
             "room": {"rid": "15", "status": 0}},
            {"type": "travel", "ts": 1797879919, "ets": 1797879924,
             "travel": {"dest": "room", "rid": "3"}},
            {"type": "room", "ts": 1797879924, "ets": 1797879951,
             "room": {"rid": "3", "status": 0}},
        ])
        d = self.archive._parse_derived(raw)
        assert d["room_visits"] == [
            {"rid": "15", "ts": 1797879669, "ets": 1797879919},
            {"rid": "3", "ts": 1797879924, "ets": 1797879951},
        ]

    def test_room_visits_drops_invalid_ets(self):
        """#349 — keep legacy {rid, ts} shape when ets is absent or invalid
        and there is no later boundary event."""
        for bad_ets in (99, "bad", True, None, float("inf")):
            raw = _raw(fin_events=[
                {"type": "room", "ts": 100, "ets": bad_ets, "room": {"rid": "1", "status": 0}},
            ])
            assert self.archive._parse_derived(raw)["room_visits"] == [
                {"rid": "1", "ts": 100},
            ]
        raw_eq = _raw(fin_events=[
            {"type": "room", "ts": 600, "ets": 600, "room": {"rid": "6", "status": 0}},
        ])
        assert self.archive._parse_derived(raw_eq)["room_visits"] == [
            {"rid": "6", "ts": 600, "ets": 600},
        ]

    def test_room_visits_caps_constant_mission_end_ets_at_next_boundary(self):
        """PR #351 — older captures repeat the mission-end ets on every event;
        cap each room visit at the next room/travel/charge/evac event's ts."""
        mission_end = 1000
        raw = _raw(fin_events=[
            {"type": "room", "ts": 100, "ets": mission_end,
             "room": {"rid": "1", "status": 0}},
            {"type": "travel", "ts": 250, "ets": mission_end,
             "travel": {"dest": "room", "rid": "2"}},
            {"type": "room", "ts": 270, "ets": mission_end,
             "room": {"rid": "2", "status": 0}},
            {"type": "traversal", "ts": 350, "ets": mission_end,
             "traversal": {"rid": "9"}},
            {"type": "evac", "ts": 400, "ets": mission_end},
            {"type": "room", "ts": 450, "ets": mission_end,
             "room": {"rid": "3", "status": 0}},
            {"type": "charge", "ts": 600, "ets": mission_end},
            {"type": "room", "ts": 700, "ets": mission_end,
             "room": {"rid": "4", "status": 0}},
        ])
        visits = self.archive._parse_derived(raw)["room_visits"]
        assert visits == [
            {"rid": "1", "ts": 100, "ets": 250},
            {"rid": "2", "ts": 270, "ets": 400},
            {"rid": "3", "ts": 450, "ets": 600},
            {"rid": "4", "ts": 700, "ets": 1000},
        ]
        assert MissionArchive.time_per_room(visits) == {
            "1": 150, "2": 130, "3": 150, "4": 300,
        }

    def test_room_visits_preserves_original_order(self):
        """Order matters — time-per-room is derived from consecutive
        entries' ts deltas, so this must NOT be deduplicated or sorted by
        rid (unlike traversal_rids, which intentionally is deduplicated)."""
        raw = _raw(fin_events=[
            {"type": "room", "ts": 100, "room": {"rid": "1", "status": 1}},
            {"type": "room", "ts": 200, "room": {"rid": "2", "status": 1}},
            {"type": "room", "ts": 300, "room": {"rid": "1", "status": 0}},
        ])
        d = self.archive._parse_derived(raw)
        assert [v["rid"] for v in d["room_visits"]] == ["1", "2", "1"]

    def test_room_visits_skips_events_without_ts(self):
        raw = _raw(fin_events=[
            {"type": "room", "room": {"rid": "1", "status": 0}},  # no ts
        ])
        d = self.archive._parse_derived(raw)
        assert d["room_visits"] == []

    def test_room_visits_empty_when_no_room_events(self):
        raw = _raw(fin_events=[_traversal("19", "21")])
        d = self.archive._parse_derived(raw)
        assert d["room_visits"] == []

    def test_traversal_rids_extracted(self):
        raw = _raw(fin_events=[_traversal("19", "21")])
        d = self.archive._parse_derived(raw)
        assert "19" in d["traversal_rids"]
        assert "21" in d["traversal_rids"]

    def test_planned_room_order(self):
        raw = _raw(upcoming=["19", "21", "5"])
        d = self.archive._parse_derived(raw)
        assert d["planned_room_order"] == ["19", "21", "5"]

    def test_planned_room_order_lewis_format(self):
        raw = _raw(upcoming=[
            {"type": "rid", "rid": "19"},
            {"type": "rid", "rid": "21"},
        ])
        d = self.archive._parse_derived(raw)
        assert d["planned_room_order"] == ["19", "21"]

    @pytest.mark.parametrize("name", [
        "prime_x1_app_rooms_evac", "prime_mini_ha_room_stopped_sent_home",
    ])
    def test_recharges_of_recorded_histories(self, name):
        """The events are called `charge`; `recharge` was counted, which no
        history has. With and without the robot's own count, `chrgs`."""
        text = (FIXTURES / "recordings" / f"{name}.json").read_text(encoding="utf-8")
        recharged = [r for r in _histories(json.loads(text)) if r["chrgs"]]
        assert recharged
        for record in recharged:
            assert self.archive._parse_derived(record)["recharge_count"] == record["chrgs"]
            bare = {k: v for k, v in record.items() if k != "chrgs"}
            assert self.archive._parse_derived(bare)["recharge_count"] == record["chrgs"]

    def test_a_recorded_zero_is_kept_and_a_missing_figure_stays_unknown(self):
        """#352 (@BookCatKid, j7): 0 was stored as if it were missing."""
        keys = {"dirt": "dirt", "runM": "run_min", "sqft": "sqft"}
        zeros = self.archive._parse_derived({**_raw(), **dict.fromkeys(keys, 0)})
        assert [zeros[k] for k in keys.values()] == [0, 0, 0]
        absent = {k: v for k, v in _raw().items() if k not in keys}
        unknown = self.archive._parse_derived(absent)
        assert [unknown[k] for k in keys.values()] == [None, None, None]

    def test_missions_without_dirt_count_towards_the_dirt_baseline(self):
        clean = [self.archive._parse_derived(_raw(n, dirt=0)) for n in range(1, 20)]
        dirty = [self.archive._parse_derived(_raw(n, dirt=40)) for n in range(20, 23)]
        assert MissionStore.compute_archive_stats(clean + dirty)["dirt_p75"] == 0

    def test_the_robots_own_recharge_count_wins(self):
        raw = {**_raw(fin_events=[{"type": "charge"}]), "chrgs": 0}
        assert self.archive._parse_derived(raw)["recharge_count"] == 0

    def test_recharge_kidnap_count(self):
        raw = _raw(fin_events=[
            {"type": "charge"},
            {"type": "charge"},
            {"type": "kidnap"},
        ])
        d = self.archive._parse_derived(raw)
        assert d["recharge_count"] == 2
        assert d["kidnap_count"] == 1

    def test_error_in_mission(self):
        raw = _raw(fin_events=[
            {"type": "error", "error": {"code": 224}},
        ])
        d = self.archive._parse_derived(raw)
        assert 224 in d["error_in_mission"]

    def test_uses_classified_result(self):
        raw = _raw()
        raw["classified_result"] = "cancelled_by_user"
        d = self.archive._parse_derived(raw)
        assert d["result"] == "cancelled_by_user"


class TestTimePerRoom:
    """v3.2.0 ROOM-ACCESS — MissionArchive.time_per_room()."""

    def test_empty_below_two_entries(self):
        assert MissionArchive.time_per_room([]) == {}
        assert MissionArchive.time_per_room([{"rid": "1", "ts": 100}]) == {}

    def test_single_delta_attributed_to_first_room(self):
        visits = [{"rid": "1", "ts": 100}, {"rid": "2", "ts": 160}]
        assert MissionArchive.time_per_room(visits) == {"1": 60}

    def test_last_entry_contributes_nothing(self):
        """No 'next' event to delta the last room against."""
        visits = [{"rid": "1", "ts": 100}, {"rid": "2", "ts": 160}]
        result = MissionArchive.time_per_room(visits)
        assert "2" not in result

    def test_repeated_rid_accumulates(self):
        """Re-entering the same room (e.g. after an interruption) adds to
        its existing total rather than overwriting it."""
        visits = [
            {"rid": "1", "ts": 0},
            {"rid": "2", "ts": 50},
            {"rid": "1", "ts": 80},
            {"rid": "3", "ts": 110},
        ]
        result = MissionArchive.time_per_room(visits)
        assert result["1"] == 50 + 30   # two separate visits to room 1
        assert result["2"] == 30

    def test_matches_real_pyroomba_sample_shape(self):
        """Realistic shape from the actual captured payload (see
        MISSIONSTORE_FIELD_REGISTRY.md) — a single room event followed by
        travel/pause events at a later ts still yields a sensible delta."""
        visits = [{"rid": "1", "ts": 1696660084}]
        # Only one room event in that sample — confirms the "< 2 entries"
        # path is the realistic case for short/simple missions, not an
        # edge case invented for testing.
        assert MissionArchive.time_per_room(visits) == {}

    def test_negative_or_zero_delta_ignored(self):
        """Out-of-order or duplicate timestamps don't produce negative
        dwell times."""
        visits = [{"rid": "1", "ts": 100}, {"rid": "2", "ts": 100}]
        assert MissionArchive.time_per_room(visits) == {}

    def test_single_room_with_ets(self):
        """#349 — single-room mission 945 (Kitchen rid 15) uses ets - ts."""
        raw = _raw(n_mssn=945, fin_events=[
            {"type": "room", "ts": 1798512335, "ets": 1798512951,
             "room": {"rid": "15", "status": 0}},
        ])
        visits = MissionArchive()._parse_derived(raw)["room_visits"]
        assert MissionArchive.time_per_room(visits) == {"15": 616}

    def test_multi_room_with_travel_and_final_room_ets(self):
        """#349 — mission 933 excludes 5s of travel and includes final room."""
        raw = _raw(n_mssn=933, fin_events=[
            {"type": "room", "ts": 1797879669, "ets": 1797879919,
             "room": {"rid": "15", "status": 0}},
            {"type": "travel", "ts": 1797879919, "ets": 1797879924,
             "travel": {"dest": "room", "rid": "3"}},
            {"type": "room", "ts": 1797879924, "ets": 1797879951,
             "room": {"rid": "3", "status": 0}},
        ])
        visits = MissionArchive()._parse_derived(raw)["room_visits"]
        assert MissionArchive.time_per_room(visits) == {"15": 250, "3": 27}

    def test_invalid_or_malformed_ets_never_negative(self):
        """#349 — invalid/malformed ets does not produce negative durations."""
        for bad_ets in (50, "bad", None, True, float("nan"), float("inf")):
            visits = [{"rid": "1", "ts": 100, "ets": bad_ets}]
            assert MissionArchive.time_per_room(visits) == {}

    def test_legacy_entries_fall_back_to_next_ts(self):
        """#349 — entries without valid ets fall back to next_ts - ts."""
        visits = [
            {"rid": "1", "ts": 100},
            {"rid": "2", "ts": 160, "ets": 210},
        ]
        assert MissionArchive.time_per_room(visits) == {"1": 60, "2": 50}

    def test_zero_duration_ets_ignored_without_fallback(self):
        """#349 — valid ets == ts yields 0s (ignored), not next_ts - ts."""
        visits = [
            {"rid": "1", "ts": 100, "ets": 100},
            {"rid": "2", "ts": 160, "ets": 200},
        ]
        assert MissionArchive.time_per_room(visits) == {"2": 40}


class TestFindByNMssn:
    """v3.2.0 MISSION-REPLAY — MissionArchive.find_by_nMssn()."""

    def setup_method(self):
        self.archive = MissionArchive()

    def test_none_when_no_records(self):
        assert self.archive.find_by_nMssn(102) is None

    def test_finds_matching_record(self):
        self.archive._derived = [
            {"nMssn": 101, "id": "a"},
            {"nMssn": 102, "id": "b"},
        ]
        result = self.archive.find_by_nMssn(102)
        assert result is not None
        assert result["id"] == "b"

    def test_none_when_no_match(self):
        self.archive._derived = [{"nMssn": 101, "id": "a"}]
        assert self.archive.find_by_nMssn(999) is None


class TestMissionPath:
    """v3.2.0 MISSION-REPLAY — MissionArchive.mission_path()."""

    def test_empty_for_no_visits(self):
        assert MissionArchive.mission_path([]) == []

    def test_single_visit_passes_through(self):
        visits = [{"rid": "1", "ts": 100}]
        assert MissionArchive.mission_path(visits) == [{"rid": "1", "ts": 100}]

    def test_collapses_consecutive_same_room(self):
        """Multiple raw room finEvents for the same room (re-entry,
        repeated status updates) collapse to one timeline entry, keeping
        the FIRST (arrival) timestamp."""
        visits = [
            {"rid": "1", "ts": 100},
            {"rid": "1", "ts": 150},
            {"rid": "1", "ts": 200},
        ]
        assert MissionArchive.mission_path(visits) == [{"rid": "1", "ts": 100}]

    def test_preserves_distinct_room_transitions(self):
        visits = [
            {"rid": "1", "ts": 100},
            {"rid": "2", "ts": 200},
            {"rid": "3", "ts": 300},
        ]
        result = MissionArchive.mission_path(visits)
        assert [v["rid"] for v in result] == ["1", "2", "3"]

    def test_revisit_after_leaving_is_a_new_entry(self):
        """Kitchen -> Hallway -> Kitchen again is 3 entries, not
        collapsed into 2 — only CONSECUTIVE duplicates collapse."""
        visits = [
            {"rid": "1", "ts": 100},
            {"rid": "2", "ts": 200},
            {"rid": "1", "ts": 300},
        ]
        result = MissionArchive.mission_path(visits)
        assert [v["rid"] for v in result] == ["1", "2", "1"]


class TestParseTimeline:
    def setup_method(self):
        self.archive = MissionArchive()

    def test_plan_prepended(self):
        raw = _raw(upcoming=["19", "21"])
        tl = self.archive._parse_timeline(raw)
        assert tl[0][0] == "plan"
        assert tl[0][1]["rooms"] == ["19", "21"]

    def test_room_done_entry(self):
        raw = _raw(fin_events=[_room_done("19")])
        tl = self.archive._parse_timeline(raw)
        done_entries = [e for e in tl if e[0] == "room_done"]
        assert len(done_entries) == 1
        assert done_entries[0][1]["rid"] == "19"

    def test_traversal_entry(self):
        raw = _raw(fin_events=[_traversal("19", "21")])
        tl = self.archive._parse_timeline(raw)
        t_entries = [e for e in tl if e[0] == "traversal"]
        assert len(t_entries) == 1
        assert t_entries[0][1].get("srcRid") == "19"

    def test_empty_finEvents(self):
        raw = _raw()
        tl = self.archive._parse_timeline(raw)
        assert isinstance(tl, list)


class TestIsAnomalous:
    def _d(self, result="completed", kidnap=0, reloc=0, errors=None, disc=0):
        return {
            "result": result, "kidnap_count": kidnap,
            "reloc_count": reloc, "error_in_mission": errors or [],
            "disc_count": disc,
        }

    def test_completed_normal(self):
        assert MissionArchive._is_anomalous(self._d()) is False

    def test_error_result(self):
        assert MissionArchive._is_anomalous(self._d(result="error_17")) is True

    def test_kidnap(self):
        assert MissionArchive._is_anomalous(self._d(kidnap=1)) is True

    def test_high_reloc(self):
        assert MissionArchive._is_anomalous(self._d(reloc=3)) is True

    def test_reloc_below_threshold(self):
        assert MissionArchive._is_anomalous(self._d(reloc=2)) is False

    def test_error_code(self):
        assert MissionArchive._is_anomalous(self._d(errors=[224])) is True

    def test_cancelled_by_user(self):
        assert MissionArchive._is_anomalous(self._d(result="cancelled_by_user")) is False


class TestMissionArchiveAppend:
    def setup_method(self):
        self.archive = MissionArchive()

    def test_append_sets_last_nmssn(self):
        self.archive._append(_raw(n_mssn=10))
        assert self.archive.last_nMssn == 10

    def test_derived_newest_first(self):
        self.archive._append(_raw(n_mssn=1))
        self.archive._append(_raw(n_mssn=2))
        assert self.archive._derived[0]["nMssn"] == 2
        assert self.archive._derived[1]["nMssn"] == 1

    def test_timeline_co_indexed(self):
        raw = _raw(n_mssn=5, upcoming=["19"])
        self.archive._append(raw)
        assert len(self.archive._derived) == len(self.archive._timeline)
        assert self.archive._timeline[0][0][0] == "plan"

    def test_layer3_stored_for_anomalous(self):
        raw = _raw(n_mssn=7, done="stuck", pause_id=17,
                   fin_events=[_room_done("19")])
        self.archive._append(raw)
        assert 7 in self.archive._raw

    def test_layer3_not_stored_for_normal(self):
        raw = _raw(n_mssn=8)
        self.archive._append(raw)
        assert 8 not in self.archive._raw

    def test_fifo_trim(self):
        # Fill to MAX_RECORDS + 1
        for i in range(1, MAX_RECORDS + 2):
            self.archive._append(_raw(n_mssn=i))
        assert self.archive.record_count == MAX_RECORDS
        # Oldest (nMssn=1) should have been dropped
        assert self.archive._derived[-1]["nMssn"] == 2

    def test_cumulative_sqft_increments_per_mission(self):
        """v2.9.0 (J) — running total for total_cleaned_area, immune to
        the FIFO eviction that summing _derived live would suffer from."""
        self.archive._append(_raw(n_mssn=1, sqft=300.0))
        self.archive._append(_raw(n_mssn=2, sqft=400.0))
        assert self.archive.cumulative_sqft == 700.0

    def test_cumulative_sqft_survives_fifo_eviction(self):
        """The whole point of this field: once an old mission's record is
        evicted by the FIFO trim, its area must still count toward the
        running total — unlike summing _derived (the currently-held list)
        live, which would silently lose it.
        """
        for i in range(1, MAX_RECORDS + 2):
            self.archive._append(_raw(n_mssn=i, sqft=10.0))
        # MAX_RECORDS + 1 missions appended, each contributing 10.0 sqft —
        # the running total must reflect ALL of them, even though only
        # MAX_RECORDS records remain in _derived after the trim.
        assert self.archive.cumulative_sqft == (MAX_RECORDS + 1) * 10.0
        assert self.archive.record_count == MAX_RECORDS

    def test_cumulative_sqft_ignores_missing_sqft(self):
        """A record with no usable sqft must not contribute (and must not
        raise) — same null-safety as everywhere else sqft is summed."""
        self.archive._append(_raw(n_mssn=1, sqft=0.0))
        self.archive._append(_raw(n_mssn=2, sqft=300.0))
        assert self.archive.cumulative_sqft == 300.0


class TestMissionArchiveStorage:
    """Round-trip save/load through mocked HA Store."""

    @pytest.mark.asyncio
    async def test_save_load_roundtrip(self):
        archive = MissionArchive()
        archive._append(_raw(n_mssn=1))
        archive._append(_raw(n_mssn=2))
        archive._initial_load_done = True

        stored: dict = {}

        async def mock_save(data):
            stored.update(data)

        async def mock_load():
            return stored if stored else None

        store_mock = MagicMock()
        store_mock.async_save = mock_save
        store_mock.async_load = mock_load

        hass = _make_hass()
        entry_id = "test_entry"

        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            await archive.async_save(hass, entry_id)

            archive2 = MissionArchive()
            await archive2.async_load(hass, entry_id)

        assert archive2.record_count == 2
        assert archive2.last_nMssn == 2
        assert archive2.initial_load_done is True
        assert archive2._derived[0]["nMssn"] == 2  # newest first

    @pytest.mark.asyncio
    async def test_last_nmssn_start_ts_roundtrips(self):
        """v2.8.6 — the new companion field must survive a save/load cycle
        (needed by the discontinuity guard's chronological check)."""
        archive = MissionArchive()
        archive._append(_raw(n_mssn=1, start_time=99999))
        archive._last_nMssn_start_ts = 99999

        stored: dict = {}

        async def mock_save(data):
            stored.update(data)

        async def mock_load():
            return stored if stored else None

        store_mock = MagicMock()
        store_mock.async_save = mock_save
        store_mock.async_load = mock_load

        hass = _make_hass()
        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            await archive.async_save(hass, "e")

            archive2 = MissionArchive()
            await archive2.async_load(hass, "e")

        assert archive2._last_nMssn_start_ts == 99999

    @pytest.mark.asyncio
    async def test_last_nmssn_start_ts_migration_seed_from_derived(self):
        """v2.8.6 — installations upgrading from a version that never
        persisted last_nMssn_start_ts must have it seeded once from the
        currently-held derived record matching last_nMssn, not left at 0
        (which would make the discontinuity guard's chronological check
        trivially true for the first delta_update call after upgrade).
        """
        archive = MissionArchive()
        archive._append(_raw(n_mssn=5, start_time=55555))
        # Simulate OLD persisted data (no last_nMssn_start_ts key at all).
        old_data = {
            "version": 1,
            "last_nMssn": 5,
            "initial_load_done": True,
            "derived": archive._derived,
            "timeline": archive._timeline,
            "raw": {},
            "cumulative_sqft": 0.0,
        }
        store_mock = MagicMock()
        store_mock.async_load = AsyncMock(return_value=old_data)
        store_mock.async_save = AsyncMock()

        hass = _make_hass()
        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            archive2 = MissionArchive()
            await archive2.async_load(hass, "e")

        assert archive2._last_nMssn_start_ts == 55555

    @pytest.mark.asyncio
    async def test_load_empty(self):
        archive = MissionArchive()
        store_mock = MagicMock()
        store_mock.async_load = AsyncMock(return_value=None)
        hass = _make_hass()
        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            await archive.async_load(hass, "e")
        assert archive.record_count == 0

    @pytest.mark.asyncio
    async def test_cumulative_sqft_persists_across_save_load(self):
        archive = MissionArchive()
        archive._append(_raw(n_mssn=1, sqft=300.0))
        archive._append(_raw(n_mssn=2, sqft=400.0))

        stored: dict = {}

        async def mock_save(data):
            stored.update(data)

        async def mock_load():
            return stored if stored else None

        store_mock = MagicMock()
        store_mock.async_save = mock_save
        store_mock.async_load = mock_load

        hass = _make_hass()
        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            await archive.async_save(hass, "test_entry")

            archive2 = MissionArchive()
            await archive2.async_load(hass, "test_entry")

        assert archive2.cumulative_sqft == 700.0

    @pytest.mark.asyncio
    async def test_cumulative_sqft_seeded_on_first_load_for_existing_installs(self):
        """v2.9.0 (J) — MIGRATION. An existing installation already has
        archived records from before this field existed. On first load
        without a persisted "cumulative_sqft" key, the accumulator must
        be SEEDED from whatever's currently held — starting at 0.0 would
        undercount for a long time until enough NEW missions accumulate
        to "catch up", which is worse than the old live-recompute
        behaviour this field replaces.
        """
        archive = MissionArchive()
        store_mock = MagicMock()
        store_mock.async_load = AsyncMock(return_value={
            "last_nMssn": 2,
            "initial_load_done": True,
            "derived": [
                {"nMssn": 2, "sqft": 400.0},
                {"nMssn": 1, "sqft": 300.0},
            ],
            "timeline": [[], []],
            "raw": {},
            # deliberately no "cumulative_sqft" key — simulates data
            # persisted before this field was introduced
        })
        store_mock.async_save = AsyncMock()
        hass = _make_hass()
        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            await archive.async_load(hass, "e")

        assert archive.cumulative_sqft == 700.0, (
            "Must seed from the currently-held records on first load when "
            "no persisted cumulative_sqft exists yet"
        )

    @pytest.mark.asyncio
    async def test_cumulative_sqft_not_reseeded_once_persisted(self):
        """Once cumulative_sqft has been persisted (even as 0.0, a valid
        value for a robot truly with no sqft data anywhere), it must be
        loaded as-is — never re-derived from _derived on subsequent loads,
        since that live recomputation is exactly the bug this field fixes.
        """
        archive = MissionArchive()
        store_mock = MagicMock()
        store_mock.async_load = AsyncMock(return_value={
            "last_nMssn": 1,
            "initial_load_done": True,
            "derived": [{"nMssn": 1, "sqft": 999.0}],
            "timeline": [[]],
            "raw": {},
            "cumulative_sqft": 50_000.0,  # the "true" running total
        })
        store_mock.async_save = AsyncMock()
        hass = _make_hass()
        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            await archive.async_load(hass, "e")

        assert archive.cumulative_sqft == 50_000.0, (
            "Must use the persisted value, not re-sum the (possibly "
            "FIFO-trimmed) currently-held _derived list"
        )


class TestDedupByNmssn:
    """Unit tests for the pure _dedup_by_nmssn helper (no HA fixtures)."""

    def test_no_duplicates_passthrough(self):
        derived = [{"nMssn": 2}, {"nMssn": 1}]
        timeline = [["a"], ["b"]]
        out_d, out_t, removed = _dedup_by_nmssn(derived, timeline)
        assert out_d == derived
        assert out_t == timeline
        assert removed == 0

    def test_tripled_range_collapses_to_singles(self):
        """Mirrors the field data pattern: a contiguous nMssn range
        appearing exactly 3x, interleaved with newer/older single
        entries — same shape as the pre-v2.8.6-fix corruption."""
        derived = (
            [{"nMssn": 25}]
            + [{"nMssn": n} for n in range(20, 10, -1)] * 3
            + [{"nMssn": 9}]
        )
        timeline = [[f"t{i}"] for i in range(len(derived))]
        out_d, out_t, removed = _dedup_by_nmssn(derived, timeline)

        out_ids = [r["nMssn"] for r in out_d]
        assert out_ids == [25] + list(range(20, 10, -1)) + [9]
        assert removed == 20  # 10 values * 2 extra copies each
        assert len(out_t) == len(out_d)

    def test_keeps_first_occurrence_co_indexed_with_timeline(self):
        derived = [
            {"nMssn": 1, "marker": "first"},
            {"nMssn": 1, "marker": "second"},
        ]
        timeline = [["keep-me"], ["drop-me"]]
        out_d, out_t, removed = _dedup_by_nmssn(derived, timeline)
        assert removed == 1
        assert out_d == [{"nMssn": 1, "marker": "first"}]
        assert out_t == [["keep-me"]]

    def test_invalid_nmssn_never_deduped(self):
        """Records with no usable nMssn (<=0) are passed through as-is —
        mirrors the n_mssn > 0 guard used when building _archived_nmssns,
        so a string of unparseable records never collapses to one."""
        derived = [{"nMssn": 0}, {"nMssn": 0}, {"nMssn": None}]
        timeline = [[], [], []]
        out_d, out_t, removed = _dedup_by_nmssn(derived, timeline)
        assert out_d == derived
        assert removed == 0


class TestMissionArchiveDedupV1:
    """Integration tests: the one-time DEDUP-V1 cleanup gated inside
    async_load(). See _dedup_by_nmssn docstring for the bug this cleans
    up — residual corruption from the discontinuity-guard bug fixed in
    v2.8.6 Round 1/2, never retroactively cleaned from already-persisted
    archives."""

    @staticmethod
    def _corrupted_data(dedup_v1_done: bool = False) -> dict:
        """Build persisted data shaped like the field report: nMssn
        391-422 tripled, 423-425 and 386-390 single — same pattern
        observed in Jean-Christoph's own test-device archive."""
        derived = (
            [{"nMssn": n, "sqft": 10.0} for n in range(425, 422, -1)]
            + [{"nMssn": n, "sqft": 10.0} for n in range(422, 390, -1)] * 3
            + [{"nMssn": n, "sqft": 10.0} for n in range(390, 385, -1)]
        )
        timeline = [[] for _ in derived]
        return {
            "version": 1,
            "last_nMssn": 425,
            "initial_load_done": True,
            "dedup_v1_done": dedup_v1_done,
            "derived": derived,
            "timeline": timeline,
            "raw": {},
            "cumulative_sqft": sum(r["sqft"] for r in derived),
        }

    @pytest.mark.asyncio
    async def test_first_load_collapses_tripled_records(self):
        archive = MissionArchive()
        store_mock = MagicMock()
        store_mock.async_load = AsyncMock(return_value=self._corrupted_data())
        store_mock.async_save = AsyncMock()
        hass = _make_hass()

        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            await archive.async_load(hass, "e")

        nmssns = [r["nMssn"] for r in archive._derived]
        assert len(nmssns) == len(set(nmssns)), "duplicates must be gone"
        assert archive.record_count == 40  # 425..386 inclusive, unique
        assert len(archive._timeline) == archive.record_count

    @pytest.mark.asyncio
    async def test_dedup_sets_flag_and_triggers_one_save(self):
        archive = MissionArchive()
        store_mock = MagicMock()
        store_mock.async_load = AsyncMock(return_value=self._corrupted_data())
        store_mock.async_save = AsyncMock()
        hass = _make_hass()

        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            await archive.async_load(hass, "e")

        assert archive._dedup_v1_done is True
        store_mock.async_save.assert_awaited_once()
        saved_payload = store_mock.async_save.call_args.args[0]
        assert saved_payload["dedup_v1_done"] is True
        assert len({r["nMssn"] for r in saved_payload["derived"]}) == 40

    @pytest.mark.asyncio
    async def test_already_flagged_archive_is_never_rescanned(self):
        """Once dedup_v1_done is persisted, async_load must skip the scan
        entirely — even if (hypothetically, e.g. a manually-edited backup
        was restored) the data still contains duplicates. The flag is a
        hard gate, not a "rescan if dirty" check — matching the documented
        intent that DEDUP-V1 runs at most once."""
        archive = MissionArchive()
        store_mock = MagicMock()
        store_mock.async_load = AsyncMock(
            return_value=self._corrupted_data(dedup_v1_done=True)
        )
        store_mock.async_save = AsyncMock()
        hass = _make_hass()

        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            await archive.async_load(hass, "e")

        store_mock.async_save.assert_not_awaited()
        nmssns = [r["nMssn"] for r in archive._derived]
        assert len(nmssns) != len(set(nmssns)), (
            "flag already set — duplicates must be left exactly as found, "
            "proving the gate (not a content check) controls the scan"
        )

    @pytest.mark.asyncio
    async def test_clean_archive_sets_flag_without_removing_anything(self):
        """An archive with no duplicates still gets the flag set and one
        save on first load (so it never gets rescanned later either) —
        the gate is about having RUN once, not about whether it found
        anything."""
        archive = MissionArchive()
        store_mock = MagicMock()
        store_mock.async_load = AsyncMock(return_value={
            "last_nMssn": 2,
            "initial_load_done": True,
            "derived": [{"nMssn": 2, "sqft": 10.0}, {"nMssn": 1, "sqft": 10.0}],
            "timeline": [[], []],
            "raw": {},
            "cumulative_sqft": 20.0,
            # no dedup_v1_done key — simulates an upgrade from pre-v2.10.2
        })
        store_mock.async_save = AsyncMock()
        hass = _make_hass()

        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            await archive.async_load(hass, "e")

        assert archive.record_count == 2
        assert archive._dedup_v1_done is True
        store_mock.async_save.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_dedup_then_normal_save_load_roundtrip_stays_clean(self):
        """End-to-end: corrupted data in -> dedup runs and self-saves ->
        a SECOND fresh load against that now-clean, now-flagged data
        must not re-scan or re-save."""
        stored: dict = {}

        async def mock_save(data):
            stored.clear()
            stored.update(data)

        async def mock_load():
            return dict(stored) if stored else None

        store_mock = MagicMock()
        store_mock.async_save = mock_save
        store_mock.async_load = mock_load
        hass = _make_hass()

        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            stored.update(self._corrupted_data())

            archive = MissionArchive()
            await archive.async_load(hass, "e")  # triggers dedup + self-save
            assert stored["dedup_v1_done"] is True
            assert len(stored["derived"]) == 40

            archive2 = MissionArchive()
            with patch.object(
                MissionArchive, "async_save", wraps=archive2.async_save
            ) as save_spy:
                await archive2.async_load(hass, "e")
                save_spy.assert_not_called()

        assert archive2.record_count == 40



    @pytest.mark.asyncio
    async def test_new_record_appended(self):
        archive = MissionArchive()
        hass = _make_hass()
        store_mock = MagicMock()
        store_mock.async_save = AsyncMock()
        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            result = await archive.async_delta_update(_raw(n_mssn=5), hass, "e")
        assert result is True
        assert archive.record_count == 1
        assert archive.last_nMssn == 5

    @pytest.mark.asyncio
    async def test_duplicate_skipped(self):
        archive = MissionArchive()
        archive._append(_raw(n_mssn=5))
        hass = _make_hass()
        store_mock = MagicMock()
        store_mock.async_save = AsyncMock()
        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            result = await archive.async_delta_update(_raw(n_mssn=5), hass, "e")
        assert result is False
        assert archive.record_count == 1

    @pytest.mark.asyncio
    async def test_nmssn_discontinuity_does_not_permanently_block_new_missions(self):
        """v2.9.0 — DISCONTINUITY GUARD. Without this fix, a robot's nMssn
        counter resetting (factory reset, RMA replacement, etc.) would
        cause every future mission to silently collide with already-
        archived nMssn values from before the reset and get dropped
        forever, since nMssn alone is the dedup key.

        v2.8.6 — a genuine reset must ALSO look chronologically newer than
        the existing high-water mark (see async_delta_update's discontinuity
        guard) — pass an explicit start_time far in the future of the
        pre-reset history to simulate that correctly; using the default
        (n_mssn-derived) timestamp would make this look like an ordinary
        OLD duplicate of mission 1, not a reset.
        """
        archive = MissionArchive()
        # Pre-reset history: missions 1 through 5 already archived.
        for i in range(1, 6):
            archive._append(_raw(n_mssn=i))
        assert archive.last_nMssn == 5

        hass = _make_hass()
        store_mock = MagicMock()
        store_mock.async_save = AsyncMock()
        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            # Robot's counter has reset — reports "mission 1" again, but
            # this is a genuinely NEW, different mission that happened
            # long after the original mission 5 (hence the far-future
            # start_time — that's what makes this a reset, not a stale
            # duplicate of the original mission 1).
            result = await archive.async_delta_update(
                _raw(n_mssn=1, start_time=_NOW_TS + 30 * 86400), hass, "e",
            )

        assert result is True, (
            "A discontinuity must not silently block the new mission — "
            "without the fix, n_mssn=1 would already be in "
            "_archived_nmssns from before the reset and get skipped"
        )
        assert archive.record_count == 6

    @pytest.mark.asyncio
    async def test_discontinuity_warning_does_not_repeat_every_mission(self):
        """The discontinuity check resets last_nMssn to the new (lower)
        value — without that, every subsequent mission in the new epoch
        would ALSO be "< last_nMssn" and re-trigger the same clear/warning
        on every single mission until the new epoch's count organically
        catches up to the old high-water mark.
        """
        archive = MissionArchive()
        for i in range(1, 6):
            archive._append(_raw(n_mssn=i))

        hass = _make_hass()
        store_mock = MagicMock()
        store_mock.async_save = AsyncMock()
        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            await archive.async_delta_update(
                _raw(n_mssn=1, start_time=_NOW_TS + 30 * 86400), hass, "e",
            )
            # last_nMssn must now reflect the NEW epoch, not the old one.
            assert archive.last_nMssn == 1

            with patch.object(
                __import__(
                    "custom_components.roomba_plus.mission_archive",
                    fromlist=["_LOGGER"],
                )._LOGGER,
                "warning",
            ) as mock_warn:
                # Mission 2 of the new epoch — must NOT re-trigger the
                # discontinuity warning (1 < 5 would have, 2 < 1 does not).
                await archive.async_delta_update(
                    _raw(n_mssn=2, start_time=_NOW_TS + 30 * 86400 + 3600),
                    hass, "e",
                )
            mock_warn.assert_not_called()

    @pytest.mark.asyncio
    async def test_normal_sequential_missions_never_trigger_discontinuity(self):
        """Sanity check: ordinary monotonically-increasing nMssn values
        must never trigger the discontinuity path at all."""
        archive = MissionArchive()
        hass = _make_hass()
        store_mock = MagicMock()
        store_mock.async_save = AsyncMock()
        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            with patch.object(
                __import__(
                    "custom_components.roomba_plus.mission_archive",
                    fromlist=["_LOGGER"],
                )._LOGGER,
                "warning",
            ) as mock_warn:
                for i in range(1, 6):
                    await archive.async_delta_update(_raw(n_mssn=i), hass, "e")
            mock_warn.assert_not_called()
        assert archive.record_count == 5
        assert archive.last_nMssn == 5

    @pytest.mark.asyncio
    async def test_unarchived_older_record_below_highwater_is_not_a_discontinuity(self):
        """v2.8.6 CONFIRMED FIELD BUG (Thonno) — async_delta_update() is, in
        practice, re-fed the entire recent cloud-history window on EVERY
        coordinator refresh (not only once per genuinely-new mission,
        despite the docstring). The oldest record in that window is
        routinely BELOW the high-water mark simply because it's an older,
        legitimately-never-archived gap-filler — not a counter reset.

        Before the fix, this numerically-lower-but-never-seen-before value
        alone triggered the discontinuity clear on EVERY refresh, which in
        turn caused every already-archived record in the same re-fed
        window to be silently RE-appended as a duplicate (confirmed in the
        field: 109 -> 209 -> 309 records across two refreshes ~83 min
        apart, same robot, same "reported=742, high-water mark=858"
        warning both times).

        The fix requires the value to ALSO already be a collision in
        _archived_nmssns (a true recycled value) before declaring a
        discontinuity — an older never-archived record is numerically
        lower but is NOT a collision, so it must now just append
        normally, with NO warning and NO dedup-set clear.
        """
        archive = MissionArchive()
        # Recent missions already archived — high-water mark is 858.
        for n in (850, 851, 852, 856, 858):
            archive._append(_raw(n_mssn=n))
        assert archive.last_nMssn == 858
        archived_before = set(archive._archived_nmssns)

        hass = _make_hass()
        store_mock = MagicMock()
        store_mock.async_save = AsyncMock()
        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            with patch.object(
                __import__(
                    "custom_components.roomba_plus.mission_archive",
                    fromlist=["_LOGGER"],
                )._LOGGER,
                "warning",
            ) as mock_warn:
                # 742 was never archived before — a legitimate gap, not a
                # recycled value. Far below last_nMssn=858 but NOT a collision.
                result = await archive.async_delta_update(_raw(n_mssn=742), hass, "e")
            mock_warn.assert_not_called()

        assert result is True  # appended normally, as any new record would be
        assert archive.last_nMssn == 858, (
            "Must NOT have been reset to 0 — that's what caused every "
            "already-archived record in the field bug to be re-appended "
            "as a duplicate on the very next call in the same batch"
        )
        # The dedup set must be intact — none of the pre-existing entries
        # were wiped, so re-feeding 850/851/852/856/858 in the same batch
        # (as the real cloud refresh does) would correctly dedupe them.
        assert archived_before.issubset(archive._archived_nmssns)

    @pytest.mark.asyncio
    async def test_refeeding_same_batch_does_not_duplicate_after_gap_fill(self):
        """End-to-end reproduction of the exact field sequence: an older
        gap-filler (742) followed by re-feeding already-archived records
        from the same batch (850...858) must NOT create duplicates."""
        archive = MissionArchive()
        for n in (850, 851, 852, 856, 858):
            archive._append(_raw(n_mssn=n))
        count_before = archive.record_count

        hass = _make_hass()
        store_mock = MagicMock()
        store_mock.async_save = AsyncMock()
        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            await archive.async_delta_update(_raw(n_mssn=742), hass, "e")
            # Same cloud refresh re-feeds the tail of the window, including
            # records already archived before this call.
            for n in (850, 851, 852, 856, 858):
                result = await archive.async_delta_update(_raw(n_mssn=n), hass, "e")
                assert result is False, (
                    f"nMssn={n} was already archived — must be deduped, "
                    "not re-appended"
                )

        assert archive.record_count == count_before + 1  # only 742 is new


class TestMissionArchiveQueries:
    def setup_method(self):
        self.archive = MissionArchive()
        # Add records: nMssn 1 (old), 2 (recent), 3 (recent with traversal)
        old_ts = int((datetime.now(UTC) - timedelta(days=45)).timestamp())
        new_ts = int((datetime.now(UTC) - timedelta(days=5)).timestamp())

        self.archive._append(_raw(n_mssn=1, start_time=old_ts))
        self.archive._append(_raw(
            n_mssn=2, start_time=new_ts,
            fin_events=[_room_done("19")],
        ))
        self.archive._append(_raw(
            n_mssn=3, start_time=new_ts + 3600,
            fin_events=[_traversal("19", "21"), _room_done("19"), _room_done("21")],
        ))

    def test_traversal_missions(self):
        tm = self.archive.traversal_missions()
        assert len(tm) == 1
        assert tm[0]["nMssn"] == 3

    def test_recent_derived_30d(self):
        recent = self.archive.recent_derived(days=30)
        n_mssns = {r["nMssn"] for r in recent}
        assert 2 in n_mssns
        assert 3 in n_mssns
        assert 1 not in n_mssns

    def test_wifi_channel_series(self):
        channels = self.archive.wifi_channel_series(n=10)
        # All 3 records have wifi_channel=6
        assert len(channels) == 3
        assert all(c == 6 for c in channels)

    def test_latest_derived(self):
        latest = self.archive.latest_derived(n=1)
        assert len(latest) == 1
        assert latest[0]["nMssn"] == 3  # newest


class TestMissionArchiveCorruptionResilience:
    """Stress-test (real-store bug-hunt): async_load survives null records in
    the derived list. Found via field-data stress: derived=[null] made
    _safe_int(r.get(...)) raise AttributeError, uncaught by the original
    except (TypeError, ValueError, KeyError).
    """
    def _load_with(self, payload):
        from custom_components.roomba_plus.mission_archive import MissionArchive
        from unittest.mock import patch, MagicMock, AsyncMock
        import asyncio
        async def mock_load_fn():
            return payload
        store_mock = MagicMock()
        store_mock.async_load = mock_load_fn
        store_mock.async_save = AsyncMock()
        ma = MissionArchive()
        hass = MagicMock()
        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            asyncio.get_event_loop().run_until_complete(ma.async_load(hass, "e1"))
        return ma

    def test_null_record_in_derived(self):
        ma = self._load_with({
            "derived": [None, {"nMssn": 5}],
            "timeline": [],
            "raw": {},
            "last_nMssn": 0,
        })
        # null record filtered out, no crash
        assert all(isinstance(r, dict) for r in ma._derived)

    def test_null_derived_list(self):
        ma = self._load_with({"derived": None, "timeline": None, "raw": None})
        assert ma._derived == []


# ── formerly tests/test_coverage_mission_archive.py ─────────────────────────────
#
# mission_archive.py — quality scale, test-coverage.
#
# The archive is filled once from the cloud's mission history, page by page
# backwards, and then grows mission by mission. It must stop cleanly on a
# failing or empty page, never store a mission twice, and classify every
# mission from the record's own fields.

def _raw_m(n, ts, **extra):
    return {"nMssn": n, "startTime": ts, "done": "ok", "durationM": 30, **extra}


def _archive():
    a = ma.MissionArchive()
    a.async_save = AsyncMock()
    return a


def _api(first=None, pages=None):
    """A cloud client: `first` answers get_mission_history() (the first
    page), `pages` answers get_mission_history_page() (paging back)."""
    api = MagicMock()
    api.get_mission_history = AsyncMock(return_value=[] if first is None else first)
    api.get_mission_history_page = AsyncMock(
        side_effect=list(pages) if pages is not None else [[]]
    )
    return api


def _befores(api):
    return [c.kwargs.get("before") for c in api.get_mission_history_page.await_args_list]


class TestInitialLoad:
    """4.3.0b4: the first page with the Classic request, then paging back
    with get_mission_history_page() (maxReports/exclusiveStartTimestamp),
    which a 980 and an i7 were measured to answer correctly."""

    @pytest.fixture(autouse=True)
    def _no_wait(self, monkeypatch):
        monkeypatch.setattr(ma.asyncio, "sleep", AsyncMock())

    @pytest.mark.asyncio
    async def test_first_page_then_pages_back_and_stays_newest_first(self):
        api = _api(
            first=[_raw_m(3, 300), _raw_m(2, 200)],
            pages=[[_raw_m(1, 100), _raw_m(0, 50)], []],
        )
        a = _archive()
        await a.async_initial_load(api, "B", MagicMock(), "e1")

        api.get_mission_history.assert_awaited_once_with("B", count=100)
        assert _befores(api) == [200, 50], "each page continues before the oldest so far"
        assert all(
            c.kwargs.get("page_size") == 100
            for c in api.get_mission_history_page.await_args_list
        )
        assert [d["nMssn"] for d in a._derived] == [3, 2, 1, 0]
        assert len(a._timeline) == 4
        assert a.initial_load_done and not a.needs_cloud_load
        assert a._paged_back_done is True

    @pytest.mark.asyncio
    async def test_a_window_the_first_refresh_stored_is_not_asked_for_again(self):
        """The cloud coordinator's first refresh hands its window to
        async_delta_update() before this task runs; the first page would
        be the same request (the cloud ignores `count`)."""
        api = _api(first=[_raw_m(3, 300), _raw_m(2, 200)], pages=[[]])
        a = _archive()
        for record in (_raw_m(2, 200), _raw_m(3, 300)):
            await a.async_delta_update(record, MagicMock(), "e1")
        await a.async_initial_load(api, "B", MagicMock(), "e1")

        api.get_mission_history.assert_not_awaited()
        assert a.initial_load_done
        assert _befores(api) == [200], "paging back still starts behind the window"
        assert [d["nMssn"] for d in a._derived] == [3, 2]

    @pytest.mark.asyncio
    async def test_the_first_page_is_stored_by_start_time_whatever_the_cloud_order(self):
        api = _api(first=[_raw_m(2, 200), _raw_m(3, 300), _raw_m(1, 100)])
        a = _archive()
        await a.async_initial_load(api, "B", MagicMock(), "e1")
        assert [d["nMssn"] for d in a._derived] == [3, 2, 1]

    @pytest.mark.asyncio
    async def test_a_cloud_that_ignores_the_cursor_is_asked_once(self):
        """A page that brings nothing older than the cursor ends paging:
        this is what the Classic `before` did (the same window again), and
        it must not become a loop if a cloud does it with the new one."""
        window = [_raw_m(n, 1000 - n) for n in range(33, 0, -1)]
        api = _api(first=list(window), pages=[list(window), list(window)])
        a = _archive()
        await a.async_initial_load(api, "B", MagicMock(), "e1")
        api.get_mission_history.assert_awaited_once()
        assert api.get_mission_history_page.await_count == 1
        assert len(a._derived) == 33
        assert a._paged_back_done is True

    @pytest.mark.asyncio
    async def test_an_overlapping_page_adds_only_what_is_older(self):
        """The boundary mission on both pages -- even one without a
        mission number -- is not stored twice."""
        api = _api(
            first=[_raw_m(3, 300), _raw_m(None, 200)],
            pages=[[_raw_m(None, 200), _raw_m(1, 100)], [_raw_m(1, 100)]],
        )
        a = _archive()
        await a.async_initial_load(api, "B", MagicMock(), "e1")
        assert _befores(api) == [200, 100]
        assert len(a._derived) == 3

    @pytest.mark.asyncio
    async def test_a_failing_page_keeps_what_was_fetched_and_resumes_next_start(self):
        api = _api(first=[_raw_m(3, 300)], pages=[[_raw_m(2, 200)], RuntimeError("cloud")])
        a = _archive()
        await a.async_initial_load(api, "B", MagicMock(), "e1")
        assert [d["nMssn"] for d in a._derived] == [3, 2]
        assert a._paged_back_done is False and a.needs_cloud_load

        api2 = _api(first=[_raw_m(9, 900)], pages=[[_raw_m(1, 100)], []])
        await a.async_initial_load(api2, "B", MagicMock(), "e1")
        api2.get_mission_history.assert_not_awaited()
        assert _befores(api2) == [200, 100], "resumes from the oldest stored mission"
        assert [d["nMssn"] for d in a._derived] == [3, 2, 1]
        assert not a.needs_cloud_load

    @pytest.mark.asyncio
    async def test_a_refused_request_is_tried_at_the_measured_size_then_ends_paging(self):
        """Only 10 a page is measured. A 4xx at 100 is tried once at 10;
        a 4xx at 10 means the cloud refuses the request itself, and asking
        at every start would not change that."""
        from roombapy_prime import RestClientError

        api = _api(
            first=[_raw_m(3, 300)],
            pages=[RestClientError("bad request", 400), RestClientError("bad request", 400)],
        )
        a = _archive()
        await a.async_initial_load(api, "B", MagicMock(), "e1")
        sizes = [c.kwargs["page_size"] for c in api.get_mission_history_page.await_args_list]
        assert sizes == [100, 10]
        assert [d["nMssn"] for d in a._derived] == [3]
        assert a._paged_back_done is True and not a.needs_cloud_load

    @pytest.mark.asyncio
    async def test_a_page_size_the_cloud_refuses_falls_back_to_the_measured_one(self):
        from roombapy_prime import RestClientError

        api = _api(
            first=[_raw_m(3, 300)],
            pages=[RestClientError("bad request", 400), [_raw_m(2, 200)], []],
        )
        a = _archive()
        await a.async_initial_load(api, "B", MagicMock(), "e1")
        sizes = [c.kwargs["page_size"] for c in api.get_mission_history_page.await_args_list]
        assert sizes == [100, 10, 10]
        assert [d["nMssn"] for d in a._derived] == [3, 2]
        assert a._paged_back_done is True

    @pytest.mark.asyncio
    async def test_a_403_left_after_relogin_is_retried_next_start(self):
        from roombapy_prime import RestClientError

        api = _api(first=[_raw_m(3, 300)], pages=[RestClientError("forbidden", 403)])
        a = _archive()
        await a.async_initial_load(api, "B", MagicMock(), "e1")
        assert api.get_mission_history_page.await_count == 1
        assert a._paged_back_done is False and a.needs_cloud_load

    @pytest.mark.asyncio
    async def test_paging_back_stops_at_a_mission_counter_reset(self):
        """Review finding. A robot with a previous owner (or a factory
        reset, or a replacement unit) has older missions whose numbers
        are NOT lower than today's. Storing them put two missions under
        one number: the old 1-3 were skipped as duplicates, the old 4-10
        raised the high-water mark, and the next refresh took the real
        mission 1 for a new reset and stored the window twice."""
        api = _api(
            first=[_raw_m(3, 3000), _raw_m(2, 2000), _raw_m(1, 1000)],
            pages=[[_raw_m(n, n * 10) for n in range(10, 0, -1)], []],
        )
        a = _archive()
        await a.async_initial_load(api, "B", MagicMock(), "e1")
        assert [d["nMssn"] for d in a._derived] == [3, 2, 1]
        assert a.last_nMssn == 3
        assert a._paged_back_done is True
        assert api.get_mission_history_page.await_count == 1

    @pytest.mark.asyncio
    async def test_numbers_that_keep_falling_are_stored_up_to_a_reset(self):
        api = _api(
            first=[_raw_m(12, 1200), _raw_m(11, 1100)],
            pages=[[_raw_m(10, 1000), _raw_m(9, 900)], [_raw_m(8, 800), _raw_m(40, 700)]],
        )
        a = _archive()
        await a.async_initial_load(api, "B", MagicMock(), "e1")
        assert [d["nMssn"] for d in a._derived] == [12, 11, 10, 9, 8]
        assert a.last_nMssn == 12
        assert a._paged_back_done is True

    @pytest.mark.asyncio
    async def test_a_failing_first_page_marks_the_load_done_but_not_the_paging(self):
        api = _api()
        api.get_mission_history = AsyncMock(side_effect=RuntimeError("cloud"))
        a = _archive()
        await a.async_initial_load(api, "B", MagicMock(), "e1")
        assert a.initial_load_done and a._derived == []
        api.get_mission_history_page.assert_not_awaited()
        assert a.needs_cloud_load, "an empty archive tries the first page again next start"

    @pytest.mark.asyncio
    async def test_already_archived_missions_are_not_stored_twice(self):
        api = _api(first=[_raw_m(2, 200), _raw_m(1, 100)], pages=[[]])
        a = _archive()
        a._archived_nmssns = {1}
        await a.async_initial_load(api, "B", MagicMock(), "e1")
        assert [d["nMssn"] for d in a._derived] == [2]

    @pytest.mark.parametrize("first", [
        ["junk", 42],                 # nothing that is a record
        [_raw_m(1, 0)],               # no timestamp to page from
        "not a list",
    ])
    @pytest.mark.asyncio
    async def test_it_does_not_page_from_a_first_page_without_a_start_time(self, first):
        api = _api(first=first, pages=[[_raw_m(9, 900)]])
        a = _archive()
        await a.async_initial_load(api, "B", MagicMock(), "e1")
        api.get_mission_history_page.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_finished_archive_asks_nothing(self):
        api = _api()
        a = _archive()
        a._initial_load_done, a._paged_back_done = True, True
        a._append(_raw_m(1, 100))
        await a.async_initial_load(api, "B", MagicMock(), "e1")
        api.get_mission_history.assert_not_awaited()
        api.get_mission_history_page.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_an_archive_from_an_older_version_pages_back_once(self):
        """Loaded without `paged_back_done`: its first load paged with
        parameters the cloud ignored, so it holds only the recent window.
        Only the paging runs; the older missions go behind the stored
        ones and the newest stay first."""
        a = _archive()
        for n, ts in ((1, 1000), (2, 2000)):
            a._append(_raw_m(n, ts))
        a._initial_load_done = True
        sqft_before = a.cumulative_sqft
        api = _api(pages=[[_raw_m(None, 900, sqft=10), _raw_m(0, 800)], []])

        await a.async_initial_load(api, "B", MagicMock(), "e1")

        api.get_mission_history.assert_not_awaited()
        assert _befores(api) == [1000, 800]
        assert [d["start_ts"] for d in a._derived] == [
            _ts_to_iso(ts) for ts in (2000, 1000, 900, 800)
        ]
        assert a.last_nMssn == 2, "older missions do not move the high-water mark"
        assert a.cumulative_sqft == sqft_before + 10
        a.async_save.assert_awaited()

    @pytest.mark.asyncio
    async def test_paging_back_stops_at_the_cap_without_evicting(self, monkeypatch):
        """_append()'s trim drops the OLDEST record -- exactly what paging
        back just fetched. Paging stops at the cap instead."""
        monkeypatch.setattr(ma, "MAX_RECORDS", 3)
        api = _api(
            first=[_raw_m(5, 500), _raw_m(4, 400)],
            pages=[[_raw_m(3, 300), _raw_m(2, 200)], [_raw_m(1, 100)]],
        )
        a = _archive()
        await a.async_initial_load(api, "B", MagicMock(), "e1")
        assert [d["nMssn"] for d in a._derived] == [5, 4, 3]
        assert api.get_mission_history_page.await_count == 1
        assert a._paged_back_done is True

    @pytest.mark.asyncio
    async def test_paging_back_has_a_page_limit(self, monkeypatch):
        monkeypatch.setattr(ma, "_MAX_PAGE_BACK_PAGES", 2)
        api = _api(
            first=[_raw_m(9, 900)],
            pages=[[_raw_m(8, 800)], [_raw_m(7, 700)], [_raw_m(6, 600)]],
        )
        a = _archive()
        await a.async_initial_load(api, "B", MagicMock(), "e1")
        assert api.get_mission_history_page.await_count == 2
        assert a._paged_back_done is True


class TestAppendOlder:

    def test_an_older_mission_never_moves_the_high_water_mark(self):
        a = MissionArchive()
        a._append(_raw_m(3, 300))
        a._append(_raw_m(7, 100), older=True)
        assert a.last_nMssn == 3 and a._last_nMssn_start_ts == 300
        assert [d["nMssn"] for d in a._derived] == [3, 7]


class TestPagedBackPersistence:

    @pytest.mark.asyncio
    async def test_paged_back_done_roundtrips_and_is_absent_from_older_files(self):
        stored: dict = {}

        async def mock_save(data):
            stored.update(data)

        store_mock = MagicMock()
        store_mock.async_save = mock_save
        store_mock.async_load = AsyncMock(side_effect=lambda: dict(stored))
        a = MissionArchive()
        a._append(_raw_m(1, 100))
        a._initial_load_done = a._paged_back_done = True
        with patch("custom_components.roomba_plus.mission_archive.Store",
                   return_value=store_mock):
            await a.async_save(_make_hass(), "e")
            b = MissionArchive()
            await b.async_load(_make_hass(), "e")
            assert b._paged_back_done is True and not b.needs_cloud_load

            del stored["paged_back_done"]
            c = MissionArchive()
            await c.async_load(_make_hass(), "e")
        assert c.initial_load_done and c.needs_cloud_load


class TestClassification:

    def test_a_record_without_the_coordinators_word_reads_the_same_rule(self):
        """The archive had a rule of its own, which called this completed
        (#352)."""
        raw = _raw_m(1, 100) | {"done": "ok", "done_raw": "usrEnd"}
        assert MissionArchive()._parse_derived(raw)["result"] == "cancelled_by_user"

    def test_wifi_bars_with_no_signal_have_no_floor_or_stability(self):
        assert ma._wl_floor([0, 0, 0, 0, 0]) is None
        assert ma._wl_stability([0, 0, 0, 0, 0]) is None
        assert ma._wl_floor([1, 1, 1, 1, 10]) == 4

    @pytest.mark.parametrize("derived,anomalous", [
        ({"result": "completed", "disc_count": 2}, True),
        ({"result": "completed", "disc_count": 1}, False),
    ])
    def test_repeated_disconnects_make_a_mission_anomalous(self, derived, anomalous):
        assert ma.MissionArchive._is_anomalous(derived) is anomalous


class TestEventCounting:

    def test_events_are_counted_and_unknown_types_do_not_break_parsing(self):
        raw = _raw_m(5, 500, timeline={"finEvents": [
            "junk",
            {"type": "evac"}, {"type": "reloc"}, {"type": "disc"},
            {"type": "brandNewEvent"},
            {"type": "room", "room": {"rid": "3", "status": 5}},
            {"type": "room", "room": {"rid": "3", "status": 5}},
        ]})
        d = _archive()._parse_derived(raw)
        assert (d["evac_count"], d["reloc_count"], d["disc_count"]) == (1, 1, 1)
        assert d["rooms_interrupted"] == ["3"], "a room interrupted twice is listed once"

    def test_the_timeline_marks_entered_rooms_and_robot_events(self):
        raw = _raw_m(6, 600, timeline={"finEvents": [
            "junk",
            {"type": "room", "ts": 610, "room": {"rid": "3", "status": 1}},
            {"type": "kidnap", "ts": 620},
        ]})
        assert _archive()._parse_timeline(raw) == [["room_enter", {"rid": "3"}], ["kidnap", {}]]


class TestRecentDerived:

    def test_undated_and_unreadable_records_are_skipped(self):
        from homeassistant.util import dt as dt_util

        a = _archive()
        now = dt_util.utcnow().replace(tzinfo=None).isoformat()
        a._derived = [{"start_ts": None}, {"start_ts": "garbage"}, {"start_ts": now}]
        assert len(a.recent_derived(30)) == 1, "a naive timestamp is read as UTC"
