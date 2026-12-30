"""The areas and doors of a 900-series floor, with the names the user gave, kept
over every new division of the floor.

Stored in `roomba_plus_roomseg_{entry_id}`.

Why: docs/development/maps.md#the-areas
"""
from __future__ import annotations

import logging
import math
import statistics
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .room_layout import AreaInput, DoorInput
from .room_segmentation import RoomSegmentationResult, find_doors, segment_rooms

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY_PREFIX = "roomba_plus_roomseg"
_HA_STORE_VERSION = 1
PAYLOAD_VERSION = 1

# As in GridStore, which this module does not need to know.
CELL_MM = 150.0

# Missions the grid must have learned from before areas are made.
# Why: docs/development/maps.md#three-missions-come-first
MIN_MISSIONS_BEFORE_SEGMENTING = 3

MIN_NEW_CELLS_TO_RECOMPUTE = 30

# Shared cells, of those of both, from which two areas are the same.
ROOM_MATCH_JACCARD = 0.30

# Share of an area's cells inside an old zone's box from which it takes the
# zone's name; those boxes are not exact.
MIGRATION_MATCH_THRESHOLD = 0.5

# Share of an old area's cells in other areas from which it goes. Not all: a
# boundary moves a little each time.
# Why: docs/development/maps.md#an-area-is-recognised-by-its-cells
STALE_ABSORPTION_RATIO = 0.8

# A crossing this close to a door is that door's, else a second door.
# Why: docs/development/maps.md#two-rooms-can-have-more-than-one-door
DOOR_MERGE_DISTANCE_MM = 800.0

# Which areas met at each of the last recomputes: kept, not used yet. In a
# simulation it told nothing about how sure a boundary is.
MAX_BOUNDARY_HISTORY = 15

#: Share of each of two named rooms in one area from which it is divided.
#: Why: docs/development/maps.md#a-name-is-never-lost-to-the-arithmetic
NAMED_SPLIT_SHARE = 0.5

#: How many cells deep a path must be in both areas, so that one along the
#: boundary does not count.
#: Why: docs/development/maps.md#a-door-is-where-a-path-went-through
PASSAGE_DEPTH_CELLS = 3
#: How far from a door a crossing may lie and be that door's: where the path
#: entered is a step or two from where the boundary is narrowest.
PASSAGE_TO_DOOR_MM = 1200.0
#: Mission keys kept per door as evidence it is driven.
MAX_DRIVEN_BY = 20
#: Crossings kept per door, for its direction and width (room_layout).
MAX_CROSSINGS = 40
#: Points over which the direction of a crossing is taken.
DIRECTION_POINTS = 6

#: An unmatched door stays only within this many cells of both its areas.
STALE_DOOR_REACH_CELLS = 2


def area_number(room_id: str) -> str:
    """The number an area is shown with: `room_3` is `3`, on the map and in the
    naming form alike.
    """
    return room_id.removeprefix("room_")


def area_field(room_id: str) -> str:
    """The naming forms' field for one area, which is also its label."""
    return f"Area {area_number(room_id)}"


def _layout_key(room: SegRoom) -> str:
    """The layout's key for an area: its name once it has one, else its id."""
    return room.name if (room.confirmed and room.name) else room.id


def _area_order(room_id: str) -> tuple[int, str]:
    """Areas in the order of their numbers: `room_2` before `room_10`."""
    number = area_number(room_id)
    return (int(number) if number.isdigit() else 1 << 30, room_id)


@dataclass
class SegRoom:
    id: str
    cells: set[tuple[int, int]] = field(default_factory=set)
    name: str = ""
    confirmed: bool = False
    hidden: bool = False  # parity with ZoneStore.Zone.hidden (v1.7.0 L7)
    recompute_count: int = 0  # ZoneStore-confidence equivalent — see `confidence`

    @property
    def area_m2(self) -> float:
        return len(self.cells) * (CELL_MM / 1000.0) ** 2

    @property
    def confidence(self) -> float:
        """0.0 to 1.0, full after ten recomputes that found the area again."""
        return min(1.0, self.recompute_count / 10.0)

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        """(x_min, x_max, y_min, y_max) in mm from the dock, of the cells it has."""
        if not self.cells:
            return (0.0, 0.0, 0.0, 0.0)
        xs = [c[0] for c in self.cells]
        ys = [c[1] for c in self.cells]
        return (
            min(xs) * CELL_MM, (max(xs) + 1) * CELL_MM,
            min(ys) * CELL_MM, (max(ys) + 1) * CELL_MM,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "cells": [[x, y] for x, y in sorted(self.cells)],
            "name": self.name,
            "confirmed": self.confirmed,
            "hidden": self.hidden,
            "recompute_count": self.recompute_count,
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> SegRoom:
        return SegRoom(
            id=d["id"],
            cells={(int(p[0]), int(p[1])) for p in d.get("cells", [])},
            name=d.get("name", ""),
            confirmed=bool(d.get("confirmed", False)),
            hidden=bool(d.get("hidden", False)),
            recompute_count=int(d.get("recompute_count", 0)),
        )


# The newest measurements of a door's place that are kept.
MAX_DOOR_OBSERVATIONS = 20


@dataclass
class SegDoor:
    id: str
    room_a: str
    room_b: str
    cell: tuple[int, int]
    saddle_mm: float
    cx: float = 0.0
    cy: float = 0.0
    observations: list[list[float]] = field(default_factory=list)
    # `observations` are lists `[x_mm, y_mm]`, as JSON gives them back.
    # The next two are for the diagnostics (room_segmentation.find_doors).
    opening_mm: float = 0.0
    constriction: float = 0.0
    #: The missions whose path went through; empty means possibly a wall.
    driven_by: list[str] = field(default_factory=list)
    #: Crossings, [x_mm, y_mm, dx, dy] each: their direction says which way the
    #: door runs, their spread how wide it is.
    crossings: list[list[float]] = field(default_factory=list)

    def note_crossings(self, crossings: list[list[float]]) -> None:
        self.crossings.extend(crossings)
        if len(self.crossings) > MAX_CROSSINGS:
            self.crossings = self.crossings[-MAX_CROSSINGS:]

    @property
    def driven(self) -> bool:
        return bool(self.driven_by)

    def note_driven(self, mission_key: str) -> bool:
        """Record a mission that went through; True if it is new."""
        if mission_key in self.driven_by:
            return False
        self.driven_by.append(mission_key)
        if len(self.driven_by) > MAX_DRIVEN_BY:
            self.driven_by = self.driven_by[-MAX_DRIVEN_BY:]
        return True

    def update_position(self, cell: tuple[int, int]) -> None:
        """Add a measurement of the door's place; the place is the median of the newest,
        since a door is not always equally far open.
        """
        self.cell = cell
        x_mm, y_mm = cell[0] * CELL_MM, cell[1] * CELL_MM
        self.observations.append([x_mm, y_mm])
        if len(self.observations) > MAX_DOOR_OBSERVATIONS:
            self.observations = self.observations[-MAX_DOOR_OBSERVATIONS:]
        self.cx = statistics.median(p[0] for p in self.observations)
        self.cy = statistics.median(p[1] for p in self.observations)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "room_a": self.room_a,
            "room_b": self.room_b,
            "cell": [self.cell[0], self.cell[1]],
            "saddle_mm": self.saddle_mm,
            "cx": self.cx,
            "cy": self.cy,
            "observations": self.observations,
            "opening_mm": self.opening_mm,
            "constriction": self.constriction,
            "driven_by": list(self.driven_by),
            "crossings": [list(c) for c in self.crossings],
        }

    @staticmethod
    def from_dict(d: dict[str, Any]) -> SegDoor:
        return SegDoor(
            id=d["id"],
            room_a=d["room_a"],
            room_b=d["room_b"],
            cell=(int(d["cell"][0]), int(d["cell"][1])),
            saddle_mm=float(d.get("saddle_mm", 0.0)),
            cx=float(d.get("cx", 0.0)),
            cy=float(d.get("cy", 0.0)),
            observations=[[float(p[0]), float(p[1])] for p in d.get("observations", [])],
            opening_mm=float(d.get("opening_mm", 0.0)),
            constriction=float(d.get("constriction", 0.0)),
            driven_by=[str(k) for k in d.get("driven_by") or []],
            crossings=[
                [float(v) for v in c]
                for c in d.get("crossings") or []
                if isinstance(c, list) and len(c) == 4
            ],
        )


def _unordered_key(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a <= b else (b, a)


class RoomSegStore:
    def __init__(
        self,
        min_distance_cells: float = 8.0,
        merge_ratio: float = 0.55,
    ) -> None:
        self._min_distance_cells = min_distance_cells
        self._merge_ratio = merge_ratio
        #: A segmentation is running in the executor.
        self._segmenting = False
        self._reset()

    def _reset(self) -> None:
        """Back to an empty store, for a stored one that cannot be read. The tuning
        parameters stay.
        """
        self.rooms: dict[str, SegRoom] = {}
        self.doors: list[SegDoor] = []
        self.last_cell_count: int = 0
        self._next_room_n: int = 1
        self._next_door_n: int = 1
        self.migrated_from_zonestore: bool = False
        #: Whether any path was checked; until then every door counts.
        self.path_evidence: bool = False
        #: Counts every change to areas, names or doors: what is made from them is
        #: built anew only then. Not stored.
        self.revision: int = 0
        self._boundary_history: deque[list[list[str]]] = deque(maxlen=MAX_BOUNDARY_HISTORY)


    def maybe_recompute(
        self,
        cells: dict[tuple[int, int], float],
        missions_seen: int | None = None,
        paths: list[tuple[str, list[list[tuple[float, float]]]]] | None = None,
    ) -> bool:
        """Divide the floor anew if there is reason to; whether it did.

        `missions_seen` are the missions the grid learned from, not the robot's; None
        does not wait. `paths` are checked for doors (note_paths()).

        Why: docs/development/maps.md#three-missions-come-first
        """
        if not self._should_recompute(cells, missions_seen):
            return False
        self._recompute(cells)
        self.last_cell_count = len(cells)
        if paths:
            self.note_paths(paths)
        return True

    async def async_maybe_recompute(
        self,
        hass: HomeAssistant,
        cells: dict[tuple[int, int], float],
        missions_seen: int | None = None,
        paths: list[tuple[str, list[list[tuple[float, float]]]]] | None = None,
    ) -> bool:
        """maybe_recompute() with the segmentation in the executor, on a copy of the
        cells; everything that touches the store stays on the loop.

        One at a time: a call while one runs returns False, and the next mission end
        tries again.
        """
        if self._segmenting or not self._should_recompute(cells, missions_seen):
            return False
        snapshot = dict(cells)
        self._segmenting = True
        try:
            result = await hass.async_add_executor_job(self._segment, snapshot)
        finally:
            self._segmenting = False
        self._apply_segmentation(result)
        self.last_cell_count = len(snapshot)
        if paths:
            self.note_paths(paths)
        return True

    def _should_recompute(
        self, cells: dict[tuple[int, int], float], missions_seen: int | None
    ) -> bool:
        """The two gates described in maybe_recompute()."""
        if (
            not self.rooms
            and missions_seen is not None
            and missions_seen < MIN_MISSIONS_BEFORE_SEGMENTING
        ):
            return False
        if self.rooms and not self._grid_changed(cells):
            return False
        return bool(cells)

    def _grid_changed(self, cells: dict[tuple[int, int], float]) -> bool:
        """Whether the grid moved far enough from the areas to divide it anew.

        Why: docs/development/maps.md#the-areas-follow-the-grid-up-and-down
        """
        if abs(len(cells) - self.last_cell_count) >= MIN_NEW_CELLS_TO_RECOMPUTE:
            return True
        held: set[tuple[int, int]] = set()
        for room in self.rooms.values():
            held |= room.cells
        return len(cells.keys() - held) >= MIN_NEW_CELLS_TO_RECOMPUTE

    def _recompute(self, cells: dict[tuple[int, int], float]) -> None:
        self._apply_segmentation(self._segment(cells))

    def _segment(self, cells: dict[tuple[int, int], float]) -> RoomSegmentationResult:
        """The slow part, safe in the executor: it reads only the tuning values."""
        return segment_rooms(
            cells,
            cell_mm=CELL_MM,
            min_distance_cells=self._min_distance_cells,
            merge_ratio=self._merge_ratio,
        )

    def _apply_segmentation(self, result: RoomSegmentationResult) -> None:
        """Take a segmentation into the store. On the event loop."""
        self.revision += 1
        result = self._keep_named_apart(result)
        label_to_id = self._match_rooms(result)
        self._match_doors(result, label_to_id)
        pairs = sorted({_unordered_key(d.room_a, d.room_b) for d in self.doors})
        self._boundary_history.append([[a, b] for a, b in pairs])

    def _keep_named_apart(
        self, result: RoomSegmentationResult
    ) -> RoomSegmentationResult:
        """Divide an area that took in two differently named rooms: each keeps its own
        cells, the others go to the nearest.

        Why: docs/development/maps.md#a-name-is-never-lost-to-the-arithmetic
        """
        named: dict[str, set[tuple[int, int]]] = {}
        for room in self.rooms.values():
            if room.confirmed and room.name and room.cells:
                named.setdefault(room.name, set()).update(room.cells)
        if len(named) < 2:
            return result
        rooms = {label: set(cells) for label, cells in result.rooms.items()}
        next_label = max(rooms, default=-1) + 1
        divided = False
        for label in list(rooms):
            cells = rooms[label]
            holders = [
                name for name, own in named.items()
                if len(own & cells) >= NAMED_SPLIT_SHARE * len(own)
            ]
            if len(holders) < 2:
                continue
            parts = _divide_by_seeds(
                cells, [named[name] & cells for name in holders]
            )
            _LOGGER.info(
                "RoomSegStore: kept %d named rooms apart that one area took in",
                len(holders),
            )
            rooms[label] = parts[0]
            for part in parts[1:]:
                rooms[next_label] = part
                next_label += 1
            divided = True
        if not divided:
            return result
        field_ = result.dist_smooth or result.dist
        return RoomSegmentationResult(
            rooms=rooms,
            doors=find_doors(rooms, field_, CELL_MM),
            dist=result.dist,
            seeds=result.seeds,
            dist_smooth=result.dist_smooth,
        )


    @property
    def driven_doors(self) -> list[SegDoor]:
        """The doors a path went through; all of them until a path was checked."""
        if not self.path_evidence:
            return list(self.doors)
        return [d for d in self.doors if d.driven]

    def note_paths(
        self, paths: list[tuple[str, list[list[tuple[float, float]]]]]
    ) -> int:
        """Mark the doors these missions' paths went through, and return how many
        door and mission pairs were new.

        `paths` are (mission key, runs of (x_mm, y_mm)); a run has no break in it.

        Why: docs/development/maps.md#a-door-is-where-a-path-went-through
        """
        if not paths:
            return 0
        self.path_evidence = True
        room_of: dict[tuple[int, int], str] = {}
        for rid, room in self.rooms.items():
            for c in room.cells:
                room_of[c] = rid
        depth = _depth_from_boundaries(room_of)
        by_pair: dict[tuple[str, str], list[SegDoor]] = {}
        for door in self.doors:
            by_pair.setdefault(
                _unordered_key(door.room_a, door.room_b), []
            ).append(door)
        added = 0
        for key, runs in paths:
            through: dict[str, tuple[SegDoor, list[list[float]]]] = {}
            for pair, (gx, gy), vector in _passages(runs, room_of, depth):
                best, best_d = None, None
                for door in by_pair.get(pair, []):
                    d = math.hypot(door.cx - gx * CELL_MM, door.cy - gy * CELL_MM)
                    if best_d is None or d < best_d:
                        best, best_d = door, d
                if best is not None and best_d is not None and best_d <= PASSAGE_TO_DOOR_MM:
                    through.setdefault(best.id, (best, []))[1].append(vector)
            for door, vectors in through.values():
                # Once per mission: a window of missions is checked again
                # at every recompute.
                if door.note_driven(key):
                    door.note_crossings(vectors)
                    added += 1
        if added:
            self.revision += 1
        return added

    def layout_inputs(self) -> tuple[list[AreaInput], list[DoorInput]]:
        """The areas and driven doors as room_layout takes them. Areas with one name are
        one room, hidden ones are left out.
        """
        key_of: dict[str, str] = {}
        areas: list[AreaInput] = []
        for room in self.rooms.values():
            if room.hidden or not room.cells:
                continue
            key = _layout_key(room)
            key_of[room.id] = key
            areas.append(AreaInput(key=key, cells=frozenset(room.cells)))
        doors: list[DoorInput] = []
        for door in self.driven_doors:
            a, b = key_of.get(door.room_a), key_of.get(door.room_b)
            if a is None or b is None or a == b:
                continue
            doors.append(DoorInput(
                room_a=a, room_b=b, cx=door.cx, cy=door.cy,
                crossings=tuple(
                    (c[0], c[1], c[2], c[3]) for c in door.crossings
                ),
            ))
        return areas, doors

    def layout_area_ids(self) -> dict[str, list[str]]:
        """{layout room key: the ids of its areas, smallest number first}; the first is
        the id of the room.
        """
        out: dict[str, list[str]] = {}
        for room in self.rooms.values():
            if room.hidden or not room.cells:
                continue
            out.setdefault(_layout_key(room), []).append(room.id)
        for ids in out.values():
            ids.sort(key=_area_order)
        return out

    def _door_at_boundary(self, door: SegDoor) -> bool:
        """Whether a door still lies where its two areas meet."""
        a = self.rooms.get(door.room_a)
        b = self.rooms.get(door.room_b)
        if a is None or b is None:
            return False
        gx = int(math.floor(door.cx / CELL_MM))
        gy = int(math.floor(door.cy / CELL_MM))
        reach = STALE_DOOR_REACH_CELLS
        near = {
            (gx + dx, gy + dy)
            for dx in range(-reach, reach + 1)
            for dy in range(-reach, reach + 1)
        }
        return bool(near & a.cells) and bool(near & b.cells)

    def _match_rooms(self, result: RoomSegmentationResult) -> dict[int, str]:
        """Give each new cluster the id of the area it continues, or a new one, and
        return which. Settles the areas left over.

        Why: docs/development/maps.md#an-area-is-recognised-by-its-cells
        """
        matched_existing: set[str] = set()
        #: Made in this round: all their cells are in new clusters, so the check below
        #: would remove them at once.
        created_this_round: set[str] = set()
        label_to_id: dict[int, str] = {}

        # The largest first.
        labels_by_size = sorted(result.rooms.keys(), key=lambda lbl: -len(result.rooms[lbl]))

        for label in labels_by_size:
            new_cells = result.rooms[label]
            best_id, best_ratio = None, 0.0
            for rid, room in self.rooms.items():
                if rid in matched_existing:
                    continue
                inter = len(new_cells & room.cells)
                if inter == 0:
                    continue
                union = len(new_cells | room.cells)
                ratio = inter / union if union else 0.0
                if ratio > best_ratio:
                    best_ratio, best_id = ratio, rid
            if best_id is not None and best_ratio >= ROOM_MATCH_JACCARD:
                label_to_id[label] = best_id
                matched_existing.add(best_id)
                self.rooms[best_id].cells = set(new_cells)
                self.rooms[best_id].recompute_count += 1
            else:
                rid = f"room_{self._next_room_n}"
                self._next_room_n += 1
                self.rooms[rid] = SegRoom(id=rid, cells=set(new_cells))
                created_this_round.add(rid)
                label_to_id[label] = rid

        # Before _match_doors, which drops the doors of areas that are gone.
        # Why: docs/development/maps.md#an-area-is-recognised-by-its-cells
        stale_ids = []
        for rid, room in self.rooms.items():
            if (
                rid in matched_existing
                or rid in created_this_round
                or not room.cells
            ):
                continue
            # All of this round's clusters, not only the matched ones.
            absorbed = set()
            for mid in matched_existing:
                absorbed |= (room.cells & self.rooms[mid].cells)
            for new_cells in result.rooms.values():
                absorbed |= (room.cells & new_cells)
            if len(absorbed) / len(room.cells) >= STALE_ABSORPTION_RATIO:
                stale_ids.append(rid)
        for rid in stale_ids:
            self._carry_name_on_absorption(
                self.rooms[rid], matched_existing | created_this_round
            )
            _LOGGER.debug(
                "RoomSegStore: deleting %s — %d cells absorbed into another room",
                rid, len(self.rooms[rid].cells),
            )
            del self.rooms[rid]

        self._settle_unmatched(matched_existing | created_this_round)
        return label_to_id

    def _settle_unmatched(self, live_ids: set[str]) -> None:
        """An area neither found again nor taken in: it loses the cells another area
        has now, and stays only when it is named or hidden.

        Why: docs/development/maps.md#an-area-is-recognised-by-its-cells
        """
        claimed: set[tuple[int, int]] = set()
        for lid in live_ids:
            room = self.rooms.get(lid)
            if room is not None:
                claimed |= room.cells
        for rid in [r for r in self.rooms if r not in live_ids]:
            room = self.rooms[rid]
            room.cells -= claimed
            kept = room.hidden or (room.confirmed and bool(room.name))
            if room.cells and kept:
                continue
            _LOGGER.debug(
                "RoomSegStore: removing %s -- the grid no longer has its floor",
                rid,
            )
            del self.rooms[rid]

    def _carry_name_on_absorption(self, gone: SegRoom, live_ids: set[str]) -> None:
        """The name goes to the live area that took most of the old one's cells, unless
        that has its own; then the old one is logged.

        Why: docs/development/maps.md#a-name-is-never-lost-to-the-arithmetic
        """
        if not (gone.confirmed and gone.name):
            return
        best_id, best_overlap = None, 0
        for lid in live_ids:
            live = self.rooms.get(lid)
            if live is None:
                continue
            overlap = len(gone.cells & live.cells)
            if overlap > best_overlap:
                best_id, best_overlap = lid, overlap
        if best_id is None:
            return
        heir = self.rooms[best_id]
        if heir.confirmed and heir.name:
            if heir.name != gone.name:
                _LOGGER.info(
                    "RoomSegStore: area named %r merged into %r, which keeps its name",
                    gone.name, heir.name,
                )
            return
        heir.name = gone.name
        heir.confirmed = True

    def _match_doors(
        self, result: RoomSegmentationResult, label_to_id: dict[int, str]
    ) -> None:
        # Why: docs/development/maps.md#two-rooms-can-have-more-than-one-door
        existing_by_pair: dict[tuple[str, str], list[SegDoor]] = {}
        for d in self.doors:
            existing_by_pair.setdefault(_unordered_key(d.room_a, d.room_b), []).append(d)

        matched_door_ids: set[str] = set()
        new_doors: list[SegDoor] = []
        # `raw` is a dict of the segmenter, `d` above a SegDoor.
        for raw in result.doors:
            room_a = label_to_id.get(raw["a"])
            room_b = label_to_id.get(raw["b"])
            if room_a is None or room_b is None:
                continue
            key = _unordered_key(room_a, room_b)
            new_x_mm, new_y_mm = raw["cell"][0] * CELL_MM, raw["cell"][1] * CELL_MM

            # The closest door of this pair, not the first.
            best_existing, best_dist = None, None
            for existing in existing_by_pair.get(key, []):
                dist = ((existing.cx - new_x_mm) ** 2 + (existing.cy - new_y_mm) ** 2) ** 0.5
                if best_dist is None or dist < best_dist:
                    best_existing, best_dist = existing, dist

            if (
                best_existing is not None
                and best_dist is not None
                and best_dist <= DOOR_MERGE_DISTANCE_MM
            ):
                best_existing.update_position(raw["cell"])
                best_existing.saddle_mm = raw["saddle_mm"]
                best_existing.opening_mm = float(raw.get("opening_mm", 0.0))
                best_existing.constriction = float(raw.get("constriction", 0.0))
                matched_door_ids.add(best_existing.id)
                new_doors.append(best_existing)
            else:
                door = SegDoor(
                    id=f"door_{self._next_door_n}",
                    room_a=room_a, room_b=room_b,
                    cell=raw["cell"], saddle_mm=raw["saddle_mm"],
                    opening_mm=float(raw.get("opening_mm", 0.0)),
                    constriction=float(raw.get("constriction", 0.0)),
                )
                door.update_position(raw["cell"])
                self._next_door_n += 1
                matched_door_ids.add(door.id)
                new_doors.append(door)

        # A door not found this time stays while its areas are there and still meet.
        # Why: docs/development/maps.md#two-rooms-can-have-more-than-one-door
        for door in self.doors:
            if (
                door.id not in matched_door_ids
                and self._door_at_boundary(door)
            ):
                new_doors.append(door)

        self.doors = new_doors

    def migrate_from_zone_store(self, zones: list[Any]) -> int:
        """Take the names of an old version's zones, once per store, and return how many
        areas got one.

        Only confirmed zones, each to the area with the largest share of its cells in
        the zone's box. A second run would overwrite newer names.
        """
        if self.migrated_from_zonestore:
            return 0
        self.migrated_from_zonestore = True  # one-shot attempt, even if 0 zones match well enough

        migrated = 0
        for zone in zones:
            if not getattr(zone, "confirmed", False):
                continue
            x_min = getattr(zone, "x_min", 0.0) / CELL_MM
            x_max = getattr(zone, "x_max", 0.0) / CELL_MM
            y_min = getattr(zone, "y_min", 0.0) / CELL_MM
            y_max = getattr(zone, "y_max", 0.0) / CELL_MM

            best_room, best_frac = None, 0.0
            for room in self.rooms.values():
                if not room.cells:
                    continue
                inside = sum(
                    1 for (gx, gy) in room.cells
                    if x_min <= gx < x_max and y_min <= gy < y_max
                )
                frac = inside / len(room.cells)
                if frac > best_frac:
                    best_frac, best_room = frac, room

            if best_room is not None and best_frac >= MIGRATION_MATCH_THRESHOLD:
                best_room.name = getattr(zone, "name", best_room.name)
                best_room.confirmed = True
                best_room.hidden = getattr(zone, "hidden", False)
                migrated += 1

        return migrated


    def rename_room(self, room_id: str, name: str) -> bool:
        """Rename a room and mark it confirmed. Returns True if found."""
        room = self.rooms.get(room_id)
        if room is None:
            return False
        room.name = name.strip()
        room.confirmed = True
        self.revision += 1
        return True

    def hide_room(self, room_id: str) -> bool:
        """Hide an area from selectors and repair issues; True if found."""
        room = self.rooms.get(room_id)
        if room is None:
            return False
        room.hidden = True
        self.revision += 1
        return True

    def unhide_room(self, room_id: str) -> bool:
        """Show a hidden area again."""
        room = self.rooms.get(room_id)
        if room is None:
            return False
        room.hidden = False
        self.revision += 1
        return True

    def confirm_room(self, room_id: str) -> bool:
        """Mark a room confirmed without renaming it."""
        room = self.rooms.get(room_id)
        if room is None:
            return False
        room.confirmed = True
        return True


    @property
    def unconfirmed_rooms(self) -> list[SegRoom]:
        """Areas without a name from the user; hidden ones raise no repair issue."""
        return [r for r in self.rooms.values() if not r.confirmed and not r.hidden]

    @property
    def has_unconfirmed_rooms(self) -> bool:
        return bool(self.unconfirmed_rooms)

    def diagnostic_info(
        self, grid_cell_count: int | None = None
    ) -> dict[str, Any]:
        return {
            "room_count": len(self.rooms),
            "door_count": len(self.doors),
            "driven_door_count": len(self.driven_doors),
            "path_evidence": self.path_evidence,
            "last_cell_count": self.last_cell_count,
            "rooms": [
                {
                    "id": r.id, "name": r.name, "confirmed": r.confirmed,
                    "hidden": r.hidden, "confidence": round(r.confidence, 2),
                    "cell_count": len(r.cells), "area_m2": round(r.area_m2, 1),
                    "bbox_mm": [round(v) for v in r.bbox],
                }
                for r in self.rooms.values()
            ],
            "doors": [
                {
                    "id": d.id, "room_a": d.room_a, "room_b": d.room_b,
                    "saddle_mm": round(d.saddle_mm, 0),
                    "opening_mm": round(d.opening_mm, 0),
                    "constriction": round(d.constriction, 2),
                    "cx": round(d.cx), "cy": round(d.cy),
                    "observation_count": len(d.observations),
                    "driven_by_missions": len(d.driven_by),
                }
                for d in self.doors
            ],
        }


    async def async_load(self, hass: HomeAssistant, entry_id: str) -> None:
        store: Store[dict[str, Any]] = Store(hass, _HA_STORE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}")
        data: dict[str, Any] | None = await store.async_load()
        if not data:
            _LOGGER.debug("RoomSegStore: no persisted data for %s", entry_id)
            return
        if data.get("version", 0) != PAYLOAD_VERSION:
            _LOGGER.warning(
                "RoomSegStore: incompatible storage version %s for %s, starting clean",
                data.get("version"), entry_id,
            )
            return
        try:
            self.rooms = {
                d["id"]: SegRoom.from_dict(d) for d in data.get("rooms", [])
            }
            self.doors = [SegDoor.from_dict(d) for d in data.get("doors", [])]
            self.last_cell_count = int(data.get("last_cell_count", 0))
            self._next_room_n = int(data.get("next_room_n", 1))
            self._next_door_n = int(data.get("next_door_n", 1))
            self.migrated_from_zonestore = bool(data.get("migrated_from_zonestore", False))
            self.path_evidence = bool(data.get("path_evidence", False))
            raw_history = data.get("boundary_history") or []
            self._boundary_history = deque(
                (
                    [[str(a), str(b)] for a, b in entry]
                    for entry in raw_history
                    if isinstance(entry, list)
                ),
                maxlen=MAX_BOUNDARY_HISTORY,
            )
            _LOGGER.debug(
                "RoomSegStore: loaded %d rooms, %d doors for %s",
                len(self.rooms), len(self.doors), entry_id,
            )
        except Exception as exc:  # noqa: BLE001
            _LOGGER.warning("RoomSegStore: failed to load data for %s: %s", entry_id, exc)
            self._reset()

    async def async_save(self, hass: HomeAssistant, entry_id: str) -> None:
        store: Store[dict[str, Any]] = Store(hass, _HA_STORE_VERSION, f"{STORAGE_KEY_PREFIX}_{entry_id}")
        await store.async_save({
            "version": PAYLOAD_VERSION,
            "rooms": [r.to_dict() for r in self.rooms.values()],
            "doors": [d.to_dict() for d in self.doors],
            "last_cell_count": self.last_cell_count,
            "next_room_n": self._next_room_n,
            "next_door_n": self._next_door_n,
            "migrated_from_zonestore": self.migrated_from_zonestore,
            "path_evidence": self.path_evidence,
            "boundary_history": list(self._boundary_history),
        })
        _LOGGER.debug(
            "RoomSegStore: saved %d rooms, %d doors for %s",
            len(self.rooms), len(self.doors), entry_id,
        )


_NEIGHBOURS_8 = (
    (-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1),
)


def _divide_by_seeds(
    cells: set[tuple[int, int]], seeds: list[set[tuple[int, int]]]
) -> list[set[tuple[int, int]]]:
    """Divide `cells` among the seeds: each cell to the seed it is fewest
    steps from inside `cells`. A cell no seed reaches goes to the
    largest part, so nothing is lost."""
    owner: dict[tuple[int, int], int] = {}
    queue: deque[tuple[int, int]] = deque()
    for i, seed in enumerate(seeds):
        for c in seed:
            if c in cells and c not in owner:
                owner[c] = i
                queue.append(c)
    while queue:
        c = queue.popleft()
        for dx, dy in _NEIGHBOURS_8:
            n = (c[0] + dx, c[1] + dy)
            if n in cells and n not in owner:
                owner[n] = owner[c]
                queue.append(n)
    parts: list[set[tuple[int, int]]] = [set() for _ in seeds]
    for c, i in owner.items():
        parts[i].add(c)
    rest = cells - owner.keys()
    if rest:
        max(parts, key=len).update(rest)
    return [p for p in parts if p]


def _depth_from_boundaries(
    room_of: dict[tuple[int, int], str],
) -> dict[tuple[int, int], int]:
    """Steps from each cell to the nearest cell of another area."""
    depth: dict[tuple[int, int], int] = {}
    queue: deque[tuple[int, int]] = deque()
    for c, rid in room_of.items():
        for dx, dy in _NEIGHBOURS_8:
            other = room_of.get((c[0] + dx, c[1] + dy))
            if other is not None and other != rid:
                depth[c] = 0
                queue.append(c)
                break
    while queue:
        c = queue.popleft()
        for dx, dy in _NEIGHBOURS_8:
            n = (c[0] + dx, c[1] + dy)
            if n not in depth and room_of.get(n) == room_of[c]:
                depth[n] = depth[c] + 1
                queue.append(n)
    return depth


def _passages(
    runs: list[list[tuple[float, float]]],
    room_of: dict[tuple[int, int], str],
    depth: dict[tuple[int, int], int],
) -> list[tuple[tuple[str, str], tuple[int, int], list[float]]]:
    """Where a path went from deep in one area to deep in another.

    Each crossing as (area pair, the cell where the path entered the
    area it went on to, [x, y, dx, dy] of the step that entered it). An
    area with no boundary to another has no depth entry and counts as
    deep throughout.
    """
    out: list[tuple[tuple[str, str], tuple[int, int], list[float]]] = []
    for run in runs:
        room: str | None = None
        entered: tuple[tuple[int, int], str, list[float]] | None = None
        # Over the last few points: a single step says little about the direction.
        recent: deque[tuple[float, float]] = deque(maxlen=DIRECTION_POINTS)
        for x, y in run:
            recent.append((x, y))
            step = [x, y, x - recent[0][0], y - recent[0][1]]
            c = (int(math.floor(x / CELL_MM)), int(math.floor(y / CELL_MM)))
            rid = room_of.get(c)
            if rid is None:
                continue
            if room is not None and rid != room and (
                entered is None or entered[1] != rid
            ):
                entered = (c, rid, step)
            if depth.get(c, PASSAGE_DEPTH_CELLS) >= PASSAGE_DEPTH_CELLS:
                if (
                    room is not None
                    and rid != room
                    and entered is not None
                    and entered[1] == rid
                ):
                    out.append((_unordered_key(room, rid), entered[0], entered[2]))
                room = rid
                entered = None
    return out

