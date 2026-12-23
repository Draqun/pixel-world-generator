"""Shores of new small lakes: an irregular outline inside the child cells a lake may cover.

Pure geometry in child-cell units of one 4 by 4 patch; no world positions and no I/O.
"""

import heapq
import math

import numpy as np
from numpy.typing import NDArray

from pixel_world.noise import value_noise

_FINE = 8  # lattice squares across a child cell
_ROUNDS = 128  # of relaxation; enough to round a shore over the whole patch
_SHARE, _SHARE_SMALL = 0.34, 0.06  # covered of the cells: the first, plus the second for one cell
_WAVE = 0.65  # longest noise wave in square roots of the lake's cell count
_WIGGLE = 1.1  # logarithm of the strongest change the longest wave makes to the depth
_LIFT = 1.4  # depth at the outlet cell's centre against the likely shore
_LAP = 1 / 64  # lattice squares; far less than the 0.3 a shore keeps from a wet point
_GRID = 4096  # positions are fractions of a child over this, so they are exact on every level


def _bowl(inside: NDArray[np.bool_]) -> NDArray[np.float64]:
    """A smooth depth that is 0 outside the cells: level lines are rounder the higher they are."""
    depth = np.zeros(inside.shape)
    for _ in range(_ROUNDS):
        around = depth[:-2, 1:-1] + depth[2:, 1:-1] + depth[1:-1, :-2] + depth[1:-1, 2:]
        depth[1:-1, 1:-1] = (around / 4 + 1) * inside[1:-1, 1:-1]
    return depth


def _flood(value: NDArray, start: tuple[int, int], count: int) -> tuple[NDArray[np.bool_], float]:
    """The highest level whose connected part around start has count points, and that part."""
    wet = np.zeros(value.shape, dtype=bool)
    seen = {start}
    queue, level, found = [(-math.inf, start)], math.inf, 0
    while queue and (found < count or -queue[0][0] >= level):
        negative, (y, x) = heapq.heappop(queue)
        wet[y, x] = True
        found += 1
        level = min(level, -negative, float(value[start]))
        for point in ((y - 1, x), (y, x - 1), (y, x + 1), (y + 1, x)):
            if point not in seen and value[point] > 0:
                seen.add(point)
                heapq.heappush(queue, (-float(value[point]), point))
    # Fill islands: what the outside cannot reach, diagonal steps included.
    outside = np.zeros(value.shape, dtype=bool)
    outside[0] = True
    while True:
        wide = np.pad(outside, 1)
        wide = wide[:-2] | wide[1:-1] | wide[2:]
        wide = (wide[:, :-2] | wide[:, 1:-1] | wide[:, 2:]) & ~wet
        if np.array_equal(wide, outside):
            return ~outside, level
        outside = wide


def lake_shape(
    group: tuple[int, ...], source: int, bank: float, least: float, rng: np.random.Generator
) -> tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]:
    """Outline of a lake in the cells `group` of a patch, and the convex parts it consists of.

    The lake is connected, holds the centre of cell `source`, has no islands and stays `bank`
    away from every cell outside the group. It covers about `least` of the cells' area or more.
    """
    cells = np.zeros((6, 6), dtype=bool)  # with a dry rim
    for j in group:
        cells[j // 4 + 1, j % 4 + 1] = True
    square = np.pad(np.kron(cells, np.ones((_FINE, _FINE), dtype=bool)), 1)
    inside = square[:-1, :-1] & square[:-1, 1:] & square[1:, :-1] & square[1:, 1:]
    y, x = np.indices(inside.shape) / _FINE - 1
    noise = np.zeros(inside.shape)
    wave = _WAVE * math.sqrt(len(group))
    for octave, salt in enumerate(rng.integers(0, 2**63, 3, dtype=np.uint64)):
        scale = 2**octave
        if wave / scale >= 0.4:
            noise += value_noise((x * scale / wave, y * scale / wave), salt, None) / scale
    value = _bowl(inside) * np.exp(_WIGGLE * noise)
    share = max(_SHARE + _SHARE_SMALL / math.sqrt(len(group)), least)
    count = min(math.ceil(share * len(group) * _FINE**2), int(inside.sum()))
    middle = tuple(_FINE * (v + 1) + _FINE // 2 for v in divmod(source, 4))
    # Deepen the outlet cell, or a lake with its outlet in a corner would fill every cell.
    lift = _LIFT * float(np.sort(value[inside])[-count]) / value[middle]
    if lift > 1:
        away = np.hypot(y - y[middle], x - x[middle])
        value *= lift ** np.exp(-(away**2))
    wet, level = _flood(value, middle, count)

    def place(point: tuple[float, float]) -> tuple[float, float]:
        return tuple(round((v / _FINE - 1) * _GRID) / _GRID for v in point[::-1])

    def crossing(a: tuple[int, int], b: tuple[int, int]) -> tuple[float, float]:
        """Where the shore crosses a lattice edge; the same bytes from either side."""
        dry, lake = (b, a) if wet[a] else (a, b)
        low = 0.05 if inside[dry] else bank * _FINE
        t = (level - value[dry]) / max(value[lake] - value[dry], 1e-300)
        t = min(max(t, low), 0.7)  # so that a strait keeps some width
        return place(tuple(p + t * (q - p) for p, q in zip(dry, lake, strict=True)))

    parts, following = [], {}
    corners = np.stack((wet[:-1, :-1], wet[:-1, 1:], wet[1:, 1:], wet[1:, :-1]), axis=-1)
    full = corners.all(axis=-1)
    for i, k in np.argwhere(corners.any(axis=-1)).tolist():
        ring = ((i, k), (i, k + 1), (i + 1, k + 1), (i + 1, k))
        if full[i, k]:
            continue
        # Start behind a dry corner; each stretch of wet corners is one convex part.
        first = next(n for n in range(4) if not corners[i, k, n])
        part = []
        for n in range(first, first + 4):
            a, b = ring[n % 4], ring[(n + 1) % 4]
            if wet[a] != wet[b]:
                part.append(crossing(a, b))
            if wet[b]:
                part.append(place(b))
            elif part:
                following[part[-1]] = part[0]
                parts.append(part)
                part = []
    # Whole squares join into the largest aligned blocks: few parts, none of them long and thin.
    # A block laps over its neighbours, or rounding could open a slit at their corners along it.
    size = 2 * _FINE
    while size:
        blocks = full.reshape(len(full) // size, size, -1, size).all(axis=(1, 3))
        for i, k in (np.argwhere(blocks) * size).tolist():
            full[i : i + size, k : k + size] = False
            top, left, low, right = i - _LAP, k - _LAP, i + size + _LAP, k + size + _LAP
            block = ((top, left), (top, right), (low, right), (low, left))
            parts.append([place(p) for p in block])
        size //= 2
    outline = [min(following)]
    while (point := following[outline[-1]]) != outline[0]:
        outline.append(point)
    return outline, parts
