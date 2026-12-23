"""Offsets that turn grid-stepped river courses into natural lines; no I/O.

The backbone routes in four directions, so its courses run along rows and columns. Here every
larger channel is smoothed over several cells and given a small random bend. The result is an
offset per vertex of the half-cell lattice, which the displacement interpolates, so terrain,
shores and rivers move together.
"""

import numpy as np
from numpy.typing import NDArray

from pixel_world.seeds import step_rng
from pixel_world.world import DISPLACEMENT
from pixel_world.world_water import WorldBackbone

# Lattice offsets (x, y) of a cell's centre and of its ring, in mesh triangle order.
_RING = ((0, 0), (1, 0), (2, 0), (2, 1), (2, 2), (1, 2), (0, 2), (0, 1))
_ROUNDS = 200  # of the offset limit; it usually needs under 50
_SLACK = 0.03  # over a cap when the rounds may stop


def _norm(vectors: NDArray) -> NDArray:
    return np.sqrt((vectors**2).sum(axis=1))


def _limited(offset: NDArray, room: NDArray, pairs: NDArray, cap: NDArray) -> NDArray:
    """Offsets no longer than room whose difference over each pair is no longer than its cap."""
    size, axes = offset.shape
    a, b = np.concatenate((pairs, pairs[:, ::-1])).T
    most = np.tile(cap, 2)[:, None]
    # A start that already holds per component: the middle of the two Lipschitz envelopes.
    low = np.clip(offset, -room[:, None], room[:, None])
    high = low.copy()
    while True:
        previous = low.sum(), high.sum()
        np.minimum.at(low, a, low[b] + most)
        np.maximum.at(high, a, high[b] - most)
        if previous == (low.sum(), high.sum()):  # both only ever move one way
            break

    def short(vectors: NDArray) -> NDArray:
        return vectors * (room / np.maximum(_norm(vectors), np.maximum(room, 1e-300)))[:, None]

    # The bound is on whole vectors, so pull the ends of each too different pair together.
    offset = short((low + high) / 2)
    u, v = pairs.T
    for _ in range(_ROUNDS):
        delta = offset[v] - offset[u]
        far = _norm(delta)
        if (far <= cap * (1 + _SLACK)).all():
            break
        over = np.flatnonzero(far > cap)
        push = delta[over] * ((1 - cap[over] / far[over]) / 2)[:, None]
        i, j = u[over], v[over]
        total = np.stack(
            [
                np.bincount(i, push[:, k], size) - np.bincount(j, push[:, k], size)
                for k in range(axes)
            ],
            axis=1,
        )
        count = np.bincount(i, minlength=size) + np.bincount(j, minlength=size)
        offset = short(offset + total / np.maximum(count, 1)[:, None])
    # Shrink by what is left over, so the bound holds exactly.
    return offset / max(1.0, float((_norm(offset[v] - offset[u]) / cap).max()))


def smoothing_lattice(base: WorldBackbone) -> NDArray[np.float64]:
    """Offsets (face, row, column, 2 or 3) with one ghost vertex around each face.

    Units are metres on flat worlds and unit-sphere chords on spheres.
    """
    mesh, drainage, world = base.mesh, base.drainage, base.world
    sphere = world.geometry == "sphere"
    wrap = not sphere and world.boundary == "wrap_x"
    settings = DISPLACEMENT["smoothing"]
    start = mesh.vertex_positions[:, : 3 if sphere else 2]
    size, cells = len(start), len(mesh.cell_ids)
    rows, columns = mesh.layout.rows, mesh.layout.columns
    faces = cells // (rows * columns)

    # Vertex index at every lattice point of every face.
    centre = mesh.triangles[::8, 0]
    ring = mesh.triangles[:, 1].reshape(cells, 8)
    face, row, column = np.unravel_index(np.arange(cells), (faces, rows, columns))
    lattice = np.empty((faces, 2 * rows + 1, 2 * columns + 1), dtype=np.int64)
    lattice[face, 2 * row + 1, 2 * column + 1] = centre
    for k, (x, y) in enumerate(_RING):
        lattice[face, 2 * row + y, 2 * column + x] = ring[:, k]

    def wrapped(delta: NDArray) -> NDArray:
        if wrap:
            delta[:, 0] -= np.rint(delta[:, 0] / world.width_m) * world.width_m
        return delta

    pairs = np.concatenate(
        [
            np.stack((lattice[:, :, 1:].ravel(), lattice[:, :, :-1].ravel()), axis=1),
            np.stack((lattice[:, 1:].ravel(), lattice[:, :-1].ravel()), axis=1),
        ]
    )
    a, b = np.concatenate((pairs, pairs[:, ::-1])).T
    length = np.sqrt((wrapped(start[b] - start[a]) ** 2).sum(axis=1))
    spacing = np.zeros(size)
    np.maximum.at(spacing, a, length)

    # The path of each channel: centre, port, next centre. The largest inflow leads into a centre.
    index = {cell_id: i for i, cell_id in enumerate(mesh.cell_ids)}
    least = settings["min_cells"] * mesh.areas_m2.mean()
    channels = sorted(
        (
            index[f.nodes[0]]
            for f in base.features
            if f.kind in ("river", "world-outlet") and f.width_m > 0
        ),
        key=lambda i: (-drainage.accumulation_m2[i], mesh.cell_ids[i]),
    )
    before, after = np.full(size, -1), np.full(size, -1)
    sides = []
    for i in channels:
        port, target = int(drainage.outlet_ports[i]), int(drainage.targets[i])
        if port < 0 or drainage.accumulation_m2[i] < least:
            continue
        after[centre[i]], before[port] = port, centre[i]
        if target >= 0:
            after[port] = centre[target]
            if before[centre[target]] < 0:
                before[centre[target]] = port
            else:
                sides.append(port)
    # A side river heads for the stem above their join, so it arrives pointing downstream. Rivers
    # that end in the same sea or lake cell do not join: nothing leads on from its centre.
    sides = [port for port in sides if after[after[port]] >= 0]
    after[sides] = before[after[sides]]
    move = np.flatnonzero((before >= 0) & (after >= 0))

    points = start.copy()
    limit = settings["reach"] * spacing[move, None]
    for _ in range(settings["passes"]):
        here = points[move]
        pull = wrapped(points[before[move]] - here) + wrapped(points[after[move]] - here)
        points[move] = start[move] + np.clip(wrapped(here + pull / 4 - start[move]), -limit, limit)
        if sphere:
            points[move] /= np.sqrt((points[move] ** 2).sum(axis=1))[:, None]
    # Smoothing leaves a long straight leg straight; a random bend per vertex breaks it.
    draws = step_rng(world.seed, "world.water.smoothing").uniform(-1, 1, start.shape)
    points[move] += settings["jitter"] * spacing[move, None] * draws[move]
    if sphere:
        points[move] /= np.sqrt((points[move] ** 2).sum(axis=1))[:, None]
    offset = wrapped(points - start)

    # Vertices off the channels follow their neighbours.
    free = np.ones(size, dtype=bool)
    free[move] = False
    count = np.bincount(a, minlength=size)[:, None]
    for _ in range(8):
        total = np.zeros_like(offset)
        np.add.at(total, a, offset[b])
        offset[free] = (total / count)[free]

    # Bound the difference of neighbouring offsets, so the warp never folds. World edges keep
    # their place, and so do cube corners, where three faces cannot share one stencil.
    slope = settings["sphere_slope" if sphere else "flat_slope"]
    if sphere:
        corners = start[(abs(abs(start) - 3**-0.5) < 1e-9).all(axis=1)]
        away = np.min([np.sqrt(((start - c) ** 2).sum(axis=1)) for c in corners], axis=0)
        away = np.maximum(away - 2 * spacing.max(), 0)
    else:
        away = np.minimum(start[:, 1], world.height_m - start[:, 1])
        if not wrap:
            away = np.minimum(away, np.minimum(start[:, 0], world.width_m - start[:, 0]))
    room = slope * np.maximum(away, 0)
    offset = _limited(offset, room, pairs, slope * length[: len(pairs)])

    # One ghost vertex around each face, taken from the neighbouring face or the wrapped side.
    ghosted = np.pad(lattice, ((0, 0), (1, 1), (1, 1)), mode="edge")
    if wrap:
        ghosted[:, :, 0], ghosted[:, :, -1] = ghosted[:, :, -3], ghosted[:, :, 2]
    if sphere:
        next_to: list[set[int]] = [set() for _ in range(size)]
        for i, j in zip(a.tolist(), b.tolist(), strict=True):
            next_to[i].add(j)
        for f in range(faces):
            own = set(lattice[f].ravel().tolist())
            for outer, edge in (
                ((slice(1, -1), 0), lattice[f, :, 0]),
                ((slice(1, -1), -1), lattice[f, :, -1]),
                ((0, slice(1, -1)), lattice[f, 0]),
                ((-1, slice(1, -1)), lattice[f, -1]),
            ):
                # The one neighbour of an edge vertex that lies on the other face.
                ghosted[f][outer][1:-1] = [min(next_to[v] - own) for v in edge[1:-1].tolist()]
    grid = offset[ghosted]
    if not sphere:  # odd ghosts, so the interpolation is zero on a world edge too
        grid[:, 0], grid[:, -1] = -grid[:, 2], -grid[:, -3]
        if not wrap:
            grid[:, :, 0], grid[:, :, -1] = -grid[:, :, 2], -grid[:, :, -3]
    return grid
