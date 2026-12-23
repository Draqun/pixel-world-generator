"""Coordinate-keyed displacement between real positions and the carrier water is modelled on.

The backbone and its refinement live on a grid, so their shapes are straight and square. Real
positions are mapped onto that carrier: noise octaves make courses and shores irregular, then
courses are smoothed over several cells, then each river bend cell is deformed so that the
right-angle turn becomes a slant. Every step is a
homeomorphism that depends only on the position and the saved backbone, so connections survive
and no result depends on a request. No I/O.

Points are metres of shape (n, 2) on flat worlds and unit vectors of shape (n, 3) on spheres.
"""

import math
from collections.abc import Callable
from functools import partial

import numpy as np
from numpy.typing import NDArray

from pixel_world.coordinates import FACES
from pixel_world.noise import value_noise_channels
from pixel_world.seeds import step_rng
from pixel_world.smoothing import smoothing_lattice
from pixel_world.world import DISPLACEMENT
from pixel_world.world_water import FACE_ORDER, WorldBackbone

# Fixed, so an inverse never depends on what else is in its batch. A step keeps up to 0.82 of the
# error of a bend cut, which leaves under a millimetre on the largest worlds.
_ITERATIONS = 128
# Of an inverse that stops point by point. A step can keep up to 0.9 of the error (see world.py).
_INVERSE_ITERATIONS = 200
_BATCH = 16_384  # small enough for the noise temporaries to stay in cache
_EDGES = np.array(((0.0, -1.0), (1.0, 0.0), (0.0, 1.0), (-1.0, 0.0)))  # of a cell, in mesh order
_FRAMES = np.array([FACES[face] for face in FACE_ORDER], dtype=float)  # normal, right, down


def _smooth(t: NDArray) -> NDArray:
    t = np.clip(t, 0, 1)
    return t * t * (3 - 2 * t)


def _bend_shifts(base: WorldBackbone, share: float) -> NDArray[np.float64]:
    """Per cell, in half-cell units: how far a turning river's centre moves towards its chord.

    The turn is the one between the outlet and the largest channel flowing in. Where a larger side
    river joins a straight reach, the centre moves as far downstream, so the two meet at a slant.
    """
    mesh, drainage = base.mesh, base.drainage
    index = {cell_id: i for i, cell_id in enumerate(mesh.cell_ids)}
    channels = sorted(
        (
            index[f.nodes[0]]
            for f in base.features
            if f.kind in ("river", "world-outlet") and f.width_m > 0
        ),
        key=lambda i: (-drainage.accumulation_m2[i], mesh.cell_ids[i]),
    )
    least = DISPLACEMENT["smoothing"]["min_cells"] * mesh.areas_m2.mean()
    inflow, joined = {}, set()
    for i in channels:
        target = int(drainage.targets[i])
        if inflow.setdefault(target, i) != i and drainage.accumulation_m2[i] >= least:
            joined.add(target)  # the first is the largest, the others are side rivers
    shifts = np.zeros((len(mesh.cell_ids), 2))
    for i in channels:
        if i not in inflow or drainage.outlet_ports[i] < 0:
            continue
        into = _EDGES[np.flatnonzero(mesh.edge_neighbours[i] == inflow[i])[0]]
        out = _EDGES[np.flatnonzero(mesh.edge_vertices[i] == drainage.outlet_ports[i])[0]]
        if into @ out == 0:  # the reach turns
            shifts[i] = share * (into + out) / 2
        elif i in joined:  # straight, with its ports opposite each other
            shifts[i] = share * out / math.sqrt(2)
    return shifts


def _spline(t: NDArray) -> tuple[NDArray, NDArray, NDArray]:
    """Quadratic B-spline weights of the vertices before, at and after, for t in [-0.5, 0.5]."""
    return 0.5 * (0.5 - t) ** 2, 0.75 - t**2, 0.5 * (0.5 + t) ** 2


def along(columns: NDArray, direction: NDArray) -> NDArray[np.float64]:
    """The stretch along unit `direction` of positions with these Displacement.columns."""
    return np.hypot(*(columns * direction[:, None, :]).sum(axis=2).T)


class Displacement:
    """The displacement of one enabled world."""

    def __init__(self, base: WorldBackbone) -> None:
        world = base.world
        self._world = world
        self._radius = world.radius_m if world.geometry == "sphere" else None
        self._rows, self._columns = base.mesh.layout.rows, base.mesh.layout.columns
        if self._radius:
            cell = math.pi / 2 * self._radius / self._columns
        else:
            cell = max(world.width_m / self._columns, world.height_m / self._rows)
        lengths = [cell * count for count in DISPLACEMENT["coarse_wavelength_cells"]]
        half = min(lengths) / 2
        fine = [length for length in DISPLACEMENT["fine_wavelengths_m"] if length < half]
        lengths += fine
        kind = "sphere" if self._radius else "flat"
        self._fraction = DISPLACEMENT[kind + "_amplitude_fraction"]
        self._fine_fraction = DISPLACEMENT[kind + "_fine_fraction"]
        self._fine_below = half
        rng = step_rng(world.seed, "world.water.displacement")
        salts = rng.integers(0, 2**64, size=len(lengths), dtype=np.uint64)
        self.octaves = tuple(zip(lengths, salts, strict=True))
        self._shifts = _bend_shifts(base, DISPLACEMENT["bend_cut"])
        self._offsets = smoothing_lattice(base)

    def _period(self, length: float) -> int | None:
        """Lattice cells around a wrapped world: whole, so the noise joins itself."""
        world = self._world
        if self._radius or world.boundary != "wrap_x":
            return None
        return max(2, round(world.width_m / length))

    def amplitude_m(self, length: float) -> float:
        """How far the octave of this wavelength moves a point, at most per axis, in metres."""
        fraction = self._fine_fraction if length < self._fine_below else self._fraction
        # A wrapped world narrower than two wavelengths gets a finer lattice: never fold it.
        if self._period(length):
            length = min(length, self._world.width_m / 2)
        return fraction * length

    def carrier(self, first: NDArray, second: NDArray) -> NDArray[np.float64]:
        """Carrier points (n, 2 or 3) of real metres or longitude/latitude degrees, flattened."""
        return self.carrier_and_detail(first, second)[0]

    def carrier_and_detail(
        self, first: NDArray, second: NDArray
    ) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
        """The carrier points and the points where fine terrain detail is read.

        Smoothing and bend cuts shear the plane near rivers. Water and coarse relief follow them;
        the detail noise is read before both, or close-ups would show streaks.
        """
        points = self.points(first, second)
        detail = points.copy()
        for start in range(0, len(points), _BATCH):
            batch = points[start : start + _BATCH]
            for length, salt in self.octaves:
                batch = self._octave(batch, length, salt)
            detail[start : start + _BATCH] = batch
            points[start : start + _BATCH] = self._bend(self._smooth_courses(batch))
        return points, detail

    def detail(self, points: NDArray, tolerance_m: float = 1e-3) -> NDArray[np.float64]:
        """The detail points of carrier points, matching `carrier_and_detail`."""
        limit = tolerance_m / self._radius if self._radius else tolerance_m
        return self._invert(self._smooth_courses, self._unbend(points), limit)

    def real(self, points: NDArray, tolerance_m: float = 1e-3) -> NDArray[np.float64]:
        """The inverse of `carrier`, on points; for placing carrier geometry in the world.

        Octaves that move nothing further than `tolerance_m` are skipped, so a coarse raster
        need not pay for them.
        """
        return self.real_of_detail(self.detail(points, tolerance_m), tolerance_m)

    def real_of_detail(self, points: NDArray, tolerance_m: float) -> NDArray[np.float64]:
        """The real points of detail points, which only the noise octaves have moved."""
        limit = tolerance_m / self._radius if self._radius else tolerance_m
        for length, salt in reversed(self.octaves):
            if self.amplitude_m(length) > tolerance_m:
                octave = partial(self._octave, length=length, salt=salt)
                points = self._invert(octave, points, limit)
        return points

    def _invert(self, warp: Callable, points: NDArray, limit: float) -> NDArray:
        """The points that `warp`, which moves less than it is far, takes to `points`."""
        moved = points.copy()
        rows = np.arange(len(points))
        for _ in range(_INVERSE_ITERATIONS):  # each point stops on its own, whatever its batch
            error = self._wrapped(points[rows] - warp(moved[rows]))
            moved[rows] = self._step(moved[rows], error)
            rows = rows[abs(error).max(axis=1) > limit / 4]
            if not rows.size:
                break
        return moved

    def _smooth_courses(self, points: NDArray) -> NDArray:
        """Move points against the lattice offsets, interpolated by a quadratic B-spline."""
        face, cell, local = self._cells(points)
        # Lattice coordinates, shifted by one for the ghost vertex.
        u = np.clip(2 * (cell % self._columns) + local[:, 0] + 1, 0, 2 * self._columns) + 1
        v = np.clip(2 * (cell // self._columns % self._rows) + local[:, 1] + 1, 0, 2 * self._rows)
        v = v + 1
        column, row = np.floor(u + 0.5).astype(np.int64), np.floor(v + 0.5).astype(np.int64)
        across, down = _spline(u - column), _spline(v - row)
        offset = 0.0
        for j, wy in enumerate(down, -1):
            for i, wx in enumerate(across, -1):
                offset = offset + (wy * wx)[:, None] * self._offsets[face, row + j, column + i]
        return self._step(points, -offset)

    def columns(self, first: NDArray, second: NDArray, points: NDArray) -> NDArray[np.float64]:
        """Carrier metres moved by one real metre along each local axis: (position, axis, 3 or 2).

        `points` are the carrier points of those positions.
        """
        step = 0.01  # metres, far below the shortest noise wavelength
        if self._radius:
            centre = self.points(first, second)
            helper = np.where(abs(centre[:, 2:]) < 0.9, (0.0, 0.0, 1.0), (1.0, 0.0, 0.0))
            east = np.cross(helper, centre)
            east /= np.sqrt((east * east).sum(axis=1))[:, None]
            moved = [
                self.carrier(*self.positions(self._step(centre, step / self._radius * axis)))
                for axis in (east, np.cross(centre, east))
            ]
        else:
            moved = [self.carrier(first + step, second), self.carrier(first, second + step)]
        scale = (self._radius or 1.0) / step
        return np.stack([self._wrapped(other - points) * scale for other in moved], axis=1)

    def stretch(
        self, first: NDArray, second: NDArray, points: NDArray, direction: NDArray
    ) -> NDArray[np.float64]:
        """Carrier metres covered along unit `direction` by one real metre at first, second.

        A carrier distance measured along `direction`, divided by this, is the distance in the
        world, to first order.
        """
        return along(self.columns(first, second, points), direction)

    def points(self, first: NDArray, second: NDArray) -> NDArray[np.float64]:
        """World positions as points, without any displacement."""
        first, second = np.broadcast_arrays(
            np.asarray(first, dtype=float), np.asarray(second, dtype=float)
        )
        first, second = first.ravel(), second.ravel()
        if self._radius:
            lon = np.deg2rad((first + 180) % 360 - 180)
            cosine = np.where(abs(second) == 90, 0, np.cos(np.deg2rad(second)))
            z = np.sin(np.deg2rad(second))
            return np.stack((cosine * np.cos(lon), cosine * np.sin(lon), z), axis=-1)
        if self._world.boundary == "wrap_x":
            first = first % self._world.width_m
        return np.stack((first, second), axis=-1)

    def positions(self, points: NDArray) -> tuple[NDArray, NDArray]:
        """Points as metres or longitude/latitude degrees inside the world."""
        if self._radius:
            x, y, z = points.T
            lon = (np.rad2deg(np.arctan2(y, x)) + 180) % 360 - 180
            flat = np.hypot(x, y)
            return np.where(flat < 1e-15, 0.0, lon), np.rad2deg(np.arctan2(z, flat))
        world = self._world
        x = points[:, 0]
        if world.boundary != "wrap_x":
            x = np.clip(x, 0, np.nextafter(world.width_m, 0))
        return x, np.clip(points[:, 1], 0, np.nextafter(world.height_m, 0))

    def _step(self, points: NDArray, delta: NDArray) -> NDArray:
        points = points + delta
        if self._radius:
            return points / np.sqrt((points * points).sum(axis=1))[:, None]
        if self._world.boundary == "wrap_x":
            points[:, 0] %= self._world.width_m
        return points

    def _octave(self, points: NDArray, length: float, salt: np.uint64) -> NDArray:
        """One noise displacement step."""
        amplitude = self.amplitude_m(length)
        if self._radius:
            coordinates = tuple(points[:, i] * (self._radius / length) for i in range(3))
            move = np.stack(value_noise_channels(coordinates, salt, None, 3), axis=1)
            move -= (move * points).sum(axis=1)[:, None] * points
            moved = points + amplitude / self._radius * move
            return moved / np.sqrt((moved * moved).sum(axis=1))[:, None]
        world = self._world
        x, y = points[:, 0], points[:, 1]
        fade = DISPLACEMENT["edge_fade_amplitudes"] * amplitude
        period = self._period(length)
        if period:
            coordinates = (x / world.width_m * period, y / length)
        else:
            coordinates = (x / length, y / length)
        dx, dy = value_noise_channels(coordinates, salt, period, 2)
        # World edges map to themselves, so the sea and the outlets stay on them.
        if period is None:
            dx *= _smooth(np.minimum(x, world.width_m - x) / fade)
        dy *= _smooth(np.minimum(y, world.height_m - y) / fade)
        moved = np.stack((x + amplitude * dx, y + amplitude * dy), axis=1)
        if period is not None:
            moved[:, 0] %= world.width_m
        return moved

    def _wrapped(self, delta: NDArray) -> NDArray:
        """A difference of points, the short way round a wrapped world."""
        if not self._radius and self._world.boundary == "wrap_x":
            delta[:, 0] -= np.rint(delta[:, 0] / self._world.width_m) * self._world.width_m
        return delta

    def _cells(self, points: NDArray) -> tuple[NDArray, NDArray, NDArray]:
        """Owning cube face, backbone cell index and position in the cell, in [-1, 1]."""
        columns, rows = self._columns, self._rows
        if self._radius:
            axis = abs(points).argmax(axis=1)  # ties go to x before y before z
            face = 2 * axis + (points[np.arange(len(points)), axis] < 0)
            normal, right, down = (_FRAMES[face, k] for k in range(3))
            depth = (points * normal).sum(axis=1)
            u = (1 + (points * right).sum(axis=1) / depth) * columns / 2
            v = (1 + (points * down).sum(axis=1) / depth) * rows / 2
        else:
            face = np.zeros(len(points), dtype=np.int64)
            u = points[:, 0] / self._world.width_m * columns
            v = points[:, 1] / self._world.height_m * rows
        x = np.clip(np.floor(u).astype(np.int64), 0, columns - 1)
        y = np.clip(np.floor(v).astype(np.int64), 0, rows - 1)
        local = np.stack((2 * (u - x) - 1, 2 * (v - y) - 1), axis=1)
        return face, (face * rows + y) * columns + x, local

    def _from_cells(self, face: NDArray, cell: NDArray, local: NDArray) -> NDArray:
        columns, rows = self._columns, self._rows
        u = cell % columns + (local[:, 0] + 1) / 2
        v = cell // columns % rows + (local[:, 1] + 1) / 2
        if not self._radius:
            world = self._world
            return np.stack((u * world.width_m / columns, v * world.height_m / rows), axis=1)
        a, b = 2 * u / columns - 1, 2 * v / rows - 1
        points = _FRAMES[face, 0] + a[:, None] * _FRAMES[face, 1] + b[:, None] * _FRAMES[face, 2]
        return points / np.sqrt((points * points).sum(axis=1))[:, None]

    @staticmethod
    def _bump(local: NDArray) -> NDArray:
        """1 at the cell centre; it and its slope are 0 on the cell border."""
        return ((1 - local[:, 0] ** 2) * (1 - local[:, 1] ** 2))[:, None] ** 2

    def _bend(self, points: NDArray) -> NDArray:
        face, cell, local = self._cells(points)
        shift = self._shifts[cell]
        rows = np.flatnonzero(shift.any(axis=1))
        points = points.copy()
        moved = local[rows] - shift[rows] * self._bump(local[rows])
        points[rows] = self._from_cells(face[rows], cell[rows], moved)
        return points

    def _unbend(self, points: NDArray) -> NDArray:
        face, cell, local = self._cells(points)
        shift = self._shifts[cell]
        rows = np.flatnonzero(shift.any(axis=1))
        moved = local[rows]
        for _ in range(_ITERATIONS):
            moved = local[rows] + shift[rows] * self._bump(moved)
        points = points.copy()
        points[rows] = self._from_cells(face[rows], cell[rows], moved)
        return points
