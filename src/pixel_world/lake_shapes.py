"""Shores of new small lakes: an irregular outline inside the child cells a lake may cover.

Pure geometry in child-cell units of one 4 by 4 patch; no world positions and no I/O.
"""

import math

import numpy as np
from numpy.typing import NDArray

from pixel_world.noise import value_noise

_FILL = 0.69  # radius of a lake's discs, of their room; ripples and blending need the rest
_RIPPLE = 0.3  # farthest a ripple moves the shore, in local radii
_BLEND = 0.12  # how round the shore turns between two limbs, in local radii
_DISCS = 7  # along a limb
_LAP = 1 / 64  # lattice steps; less than the 0.05 a shore keeps from a wet point
_GRID = 4096  # positions are fractions of a child over this, so they are exact on every level


def _room(cells: NDArray[np.bool_], x: NDArray, y: NDArray, bank: float) -> NDArray[np.float64]:
    """Distance from each point to the banks along the cells that are not the lake's."""
    result = np.full(np.broadcast(x, y).shape, math.inf)
    around = np.pad(cells, 1)
    around = around[:-2] | around[1:-1] | around[2:]
    around = around[:, :-2] | around[:, 1:-1] | around[:, 2:]
    for i, k in np.argwhere(around & ~cells).tolist():
        dx, dy = abs(x - k + 0.5) - 0.5, abs(y - i + 0.5) - 0.5  # row and column 0 are a rim
        result = np.minimum(result, np.hypot(np.maximum(dx, 0), np.maximum(dy, 0)))
    return result - bank


def _limb(start: NDArray, end: NDArray) -> NDArray[np.float64]:
    """Discs (x, y, radius) at even steps from one disc to another, or to each of several."""
    return start + np.linspace(0, 1, _DISCS)[:, None] * (end[..., None, :] - start)


def _limbs(cells: NDArray[np.bool_], source: int, bank: float, rng: np.random.Generator) -> list:
    """A limb from the outlet's cell to the widest part of the lake, and up to two bays there."""
    y, x = np.mgrid[0.25:4:0.25, 0.25:4:0.25].reshape(2, -1)
    room = _FILL * _room(cells, x, y, bank)
    places = np.stack((x, y, room), axis=1)[room > 0]

    def near(start: NDArray, ends: NDArray, far: float) -> NDArray[np.bool_]:
        """The ends to which a limb has room all the way and is at most `far` radii long."""
        discs = _limb(start, ends)
        fits = discs[..., 2] <= _FILL * _room(cells, discs[..., 0], discs[..., 1], bank) + 1e-9
        length = np.hypot(*(ends[:, :2] - start[:2]).T)
        return fits.all(axis=1) & (length <= far * np.maximum(ends[:, 2], start[2]))

    outlet = np.array((source % 4 + 0.5, source // 4 + 0.5, _FILL * (0.5 - bank)))
    wide = places[:, 2] * rng.uniform(0.7, 1, len(places)) * near(outlet, places, 1.7)
    middle = places[np.argmax(wide)].copy() if wide.any() else outlet.copy()
    middle[2] = max(outlet[2], middle[2] * rng.uniform(0.55, 0.85))
    limbs = [_limb(outlet, middle)]
    for turn, width, far in zip(
        rng.uniform(0, 2 * math.pi, 2),
        middle[2] * rng.uniform(0.5, 0.9, 2),
        rng.uniform(0.8, 1.8, 2),
        strict=True,
    ):
        ends = places[places[:, 2] >= width] * (1, 1, 0) + (0, 0, width)
        ahead = (ends[:, :2] - middle[:2]) @ (math.cos(turn), math.sin(turn))
        ahead = ahead * near(middle, ends, far)
        if ahead.max(initial=0) > 0:
            limbs.append(_limb(middle, ends[np.argmax(ahead)]))
    return limbs


def _joined(points: NDArray[np.bool_], start: tuple[int, int]) -> NDArray[np.bool_]:
    """The points connected to start by steps along the axes."""
    found = np.zeros(points.shape, dtype=bool)
    found[start] = True
    while True:
        wide = found.copy()
        wide[1:] |= found[:-1]
        wide[:-1] |= found[1:]
        wide[:, 1:] |= found[:, :-1]
        wide[:, :-1] |= found[:, 1:]
        wide &= points
        if np.array_equal(wide, found):
            return found
        found = wide


def lake_shape(
    group: tuple[int, ...], source: int, bank: float, rng: np.random.Generator
) -> tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]:
    """Outline of a lake in the cells `group` of a patch, and the convex parts it consists of.

    The lake is connected, holds the centre of cell `source`, has no islands and no necks, and
    stays `bank` away from every cell outside the group. It need not reach into every cell.
    """
    cells = np.zeros((6, 6), dtype=bool)  # with a dry rim
    for j in group:
        cells[j // 4 + 1, j % 4 + 1] = True
    limbs = _limbs(cells, source, bank, rng)
    radius = limbs[0][-1, 2]
    fine = 2 ** max(3, math.ceil(math.log2(6 / radius)))  # lattice steps across a child cell
    discs = np.concatenate(limbs)
    reach = 1.5 * discs[:, 2:]  # a shore stays closer: see _FILL
    x0, y0 = np.floor((discs[:, :2] - reach).min(axis=0) * fine).astype(int).tolist()
    x1, y1 = np.ceil((discs[:, :2] + reach).max(axis=0) * fine).astype(int).tolist()
    x, y = np.meshgrid(np.arange(x0, x1 + 1) / fine, np.arange(y0, y1 + 1) / fine)
    # 1 at a disc's centre and 0 at its edge; the limbs add up so that the shore turns smoothly.
    total = np.zeros(x.shape)
    for discs in limbs:
        away = np.hypot(x[..., None] - discs[:, 0], y[..., None] - discs[:, 1])
        total += np.exp((1 - away / discs[:, 2]).max(axis=2) / _BLEND)
    depth = _BLEND * np.log(total)
    for octave, salt in enumerate(rng.integers(0, 2**63, 3, dtype=np.uint64)):
        wave = 1.5 * radius / 2**octave
        depth += _RIPPLE / 1.75 / 2**octave * value_noise((x / wave, y / wave), salt, None)
    middle = source // 4 * fine + fine // 2 - y0, source % 4 * fine + fine // 2 - x0
    wet = ~_joined(~_joined(depth > 0, middle), (0, 0))  # no islands

    def place(point: tuple[float, float]) -> tuple[float, float]:
        y, x = point
        return round((x + x0) / fine * _GRID) / _GRID, round((y + y0) / fine * _GRID) / _GRID

    def crossing(a: tuple[int, int], b: tuple[int, int]) -> tuple[float, float]:
        """Where the shore crosses a lattice edge; the same bytes from either side."""
        dry, lake = (b, a) if wet[a] else (a, b)
        t = -depth[dry] / max(depth[lake] - depth[dry], 1e-300)
        t = min(max(t, 0.05), 0.95)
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
    size = 8
    rows, columns = full.shape
    full = np.pad(full, ((0, -rows % size), (0, -columns % size)))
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
