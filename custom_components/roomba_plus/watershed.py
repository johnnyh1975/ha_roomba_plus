"""Floods a field from its seeds, the lowest cells first. Where two meet is the border.

The same as `skimage.segmentation.watershed` (Vincent and Soille 1991), with a priority queue.
"""
from __future__ import annotations
import heapq


def watershed(
    elevation: dict[tuple[int, int], float],
    seeds: dict[tuple[int, int], int],
    mask: set[tuple[int, int]],
) -> dict[tuple[int, int], int]:
    """{cell: label} for every cell of `mask` a seed reaches.

    `elevation`: the lowest first, so the negative distance to the edge floods from the middle of a room.
    """
    labels: dict[tuple[int, int], int] = {}
    heap: list[tuple[float, int, int, int]] = []
    counter = 0  # tie-breaker for heap stability, no other meaning
    for coord, lbl in seeds.items():
        if coord in mask:
            heapq.heappush(heap, (elevation[coord], counter, coord[0], coord[1]))
            labels[coord] = lbl
            counter += 1

    neighbors8 = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]

    while heap:
        _, _, x, y = heapq.heappop(heap)
        coord = (x, y)
        lbl = labels[coord]
        for dx, dy in neighbors8:
            nb = (x + dx, y + dy)
            if nb in mask and nb not in labels:
                labels[nb] = lbl
                heapq.heappush(heap, (elevation[nb], counter, nb[0], nb[1]))
                counter += 1

    return labels
