"""Pointwise terrain conditioning from canonical water geometry; no I/O, no random state."""

import math
from collections.abc import Iterator
from functools import lru_cache

import numpy as np
from numpy.typing import NDArray

from pixel_world.overview import anchor_distance_m
from pixel_world.water_refinement import CellState, RefinedWater, root_cells
from pixel_world.world import WorldDefinition
from pixel_world.world_water import WorldBackbone, generate_backbone

_SEA, _LAKE, _RIVER = 1, 2, 3
_BATCH = 32_768
_CELL_M = 256.0
_TOLERANCE_M = 1e-6  # shared polygon edges and wet rims must not flicker on roundoff
_ANCHOR_M = 1e-6  # a sample centre computed in floating point is still the anchor itself


def _dot(a: NDArray, b: NDArray) -> NDArray:
    # Spelled out: a reduction over a length-2 or -3 axis dominates the whole run time.
    total = a[..., 0] * b[..., 0] + a[..., 1] * b[..., 1]
    return total + a[..., 2] * b[..., 2] if a.shape[-1] == 3 else total


def _every(mask: NDArray) -> NDArray:
    """mask.all(axis=1) for a few columns, without the slow short-axis reduction."""
    result = mask[:, 0].copy()
    for column in range(1, mask.shape[1]):
        result &= mask[:, column]
    return result


def _unit(vector: NDArray) -> NDArray:
    length = np.sqrt(_dot(vector, vector))[..., None]
    return vector / np.where(length > 0, length, 1)


def _directions(lon: NDArray, lat: NDArray) -> NDArray:
    cosine = np.where(abs(lat) == 90, 0, np.cos(np.deg2rad(lat)))
    lon = np.deg2rad((lon + 180) % 360 - 180)
    return np.stack((cosine * np.cos(lon), cosine * np.sin(lon), np.sin(np.deg2rad(lat))), axis=-1)


def _closest(p: NDArray, a: NDArray, b: NDArray, radius: float | None) -> tuple:
    """Metres from p to segment (flat) or minor great-circle arc ab, and both endpoint weights."""
    if radius is None:
        step = b - a
        length = _dot(step, step)
        t = np.clip(_dot(p - a, step) / np.where(length > 0, length, 1), 0, 1)
        gap = p - a - t[..., None] * step
        return np.sqrt(_dot(gap, gap)), t, 1 - t
    normal = _unit(np.cross(a, b))
    q = _unit(p - _dot(p, normal)[..., None] * normal)
    from_a, to_b = _dot(np.cross(a, q), normal), _dot(np.cross(q, b), normal)
    between = (from_a >= 0) & (to_b >= 0) & (from_a + to_b > 0)
    near_a = _dot(p - a, p - a) <= _dot(p - b, p - b)
    q = np.where(between[..., None], q, np.where(near_a[..., None], a, b))
    from_a = np.where(between, from_a, np.where(near_a, 0.0, 1.0))
    to_b = np.where(between, to_b, np.where(near_a, 1.0, 0.0))
    chord = np.sqrt(_dot(p - q, p - q))
    return 2 * radius * np.arcsin(np.minimum(chord / 2, 1)), from_a, to_b


class _Index:
    """Multi-level grid over boxes: an item no wider than its cell spans at most 2 per axis."""

    def __init__(self, low: NDArray, high: NDArray, cell: float) -> None:
        self.low, self.high = low, high
        self.levels = []
        if not len(low):
            return
        level = np.ceil(np.log2(np.maximum((high - low).max(axis=1) / cell, 1))).astype(np.int64)
        for value in np.unique(level):
            items = np.flatnonzero(level == value)
            size = cell * 2.0**value
            first = np.floor(low[items] / size).astype(np.int64)
            last = np.floor(high[items] / size).astype(np.int64)
            keys, owners = [], []
            for corner in range(2 ** low.shape[1]):
                upper = (corner >> np.arange(low.shape[1])) & 1
                used = ((upper == 0) | (last > first)).all(axis=1)
                keys.append(self._key(np.where(upper, last, first)[used]))
                owners.append(items[used])
            keys, owners = np.concatenate(keys), np.concatenate(owners)
            order = np.argsort(keys, kind="stable")
            self.levels.append((size, keys[order], owners[order]))

    @staticmethod
    def _key(cells: NDArray) -> NDArray:
        key = np.zeros(len(cells), dtype=np.int64)
        for axis in range(cells.shape[1]):
            key = (key << 21) + cells[:, axis] + (1 << 20)
        return key

    def pairs(self, points: NDArray) -> Iterator[tuple[NDArray, NDArray]]:
        """Matching (point, item) indices whose boxes contain the point."""
        for size, keys, owners in self.levels:
            wanted = self._key(np.floor(points / size).astype(np.int64))
            start = np.searchsorted(keys, wanted, "left")
            count = np.searchsorted(keys, wanted, "right") - start
            point = np.repeat(np.arange(len(points)), count)
            item = owners[
                np.arange(len(point)) + np.repeat(start - np.cumsum(count) + count, count)
            ]
            for axis in range(points.shape[1]):
                value = points[:, axis].take(point)
                keep = (value >= self.low[:, axis].take(item)) & (
                    value <= self.high[:, axis].take(item)
                )
                point, item = point[keep], item[keep]
            yield point, item


@lru_cache(maxsize=1)
def water_model(world: WorldDefinition) -> tuple[WorldBackbone, tuple[CellState, ...]]:
    """An enabled world's backbone and root cells, kept for one world; a pure function of it."""
    base = generate_backbone(world, world.hydrology)
    return base, root_cells(base)


class WaterConditioner:
    """Lower terrain around physical water; only finer geometry is tapered at overview anchors."""

    def __init__(
        self,
        base: WorldBackbone,
        water: RefinedWater | None = None,
        cells: tuple[CellState, ...] | None = None,
    ) -> None:
        if water is not None and water.model_id != base.model_id:
            raise ValueError("refined water belongs to a different hydrology model")
        self._world = world = base.world
        self._radius = world.radius_m if world.geometry == "sphere" else None
        self._scale = self._radius or 1.0
        self._period = world.width_m if world.boundary == "wrap_x" else None
        self._bank_m = float(base.settings.to_dict()["max_bank_span_m"])
        cells = root_cells(base) if cells is None else cells
        features = {f.feature_id: f for c in cells for f in c.inherited}
        shapes = {(s.feature_id, s.parent_id, s.vertices): s for c in cells for s in c.footprints}
        rivers = [(f, False) for f in features.values()]
        polygons = [(s, False) for s in shapes.values()]
        if water is not None:
            rivers += [(f, True) for f in water.features if f.feature_id not in features]
            polygons += [
                (s, True)
                for s in water.footprints
                if (s.feature_id, s.parent_id, s.vertices) not in shapes
            ]
        channels = ("river", "world-outlet")  # a wide outlet is the river's last reach
        self._build_rivers(
            [(f, fine) for f, fine in rivers if f.kind in channels and f.width_m > 0]
        )
        self._build_polygons(polygons)

    def _bed(self, surface: NDArray) -> NDArray:
        """Highest encoded step at least one whole uint16 step below the surface."""
        world = self._world
        return np.floor((surface - world.height_min_m) * 65535 / world.height_range_m - 1)

    def _continuous(self, x: NDArray) -> None:
        """Unwrap consecutive x coordinates in place so geometry never jumps across the join."""
        if self._period is not None:
            for i in range(1, len(x)):
                x[i] -= round((x[i] - x[i - 1]) / self._period) * self._period

    def _copies(self, vertices: NDArray, reach: NDArray) -> tuple:
        """Item index and vertices, repeated one period either side where they can reach the map."""
        items = np.arange(len(vertices))
        if self._period is None:
            return items, vertices
        kept, moved = [], []
        for shift in (-self._period, 0.0, self._period):
            copy = vertices + (shift, 0.0)
            used = (copy[..., 0].max(axis=1) + reach >= 0) & (
                copy[..., 0].min(axis=1) - reach <= self._period
            )
            kept.append(items[used])
            moved.append(copy[used])
        return np.concatenate(kept), np.concatenate(moved)

    def _box_index(self, vertices: NDArray, pad: NDArray) -> _Index:
        cell = _CELL_M
        low = vertices.min(axis=1) * self._scale - pad[:, None]
        high = vertices.max(axis=1) * self._scale + pad[:, None]
        if len(low):
            cell = max(cell, float(max(abs(low).max(), abs(high).max())) / 2**19)
        return _Index(low, high, cell)

    def _build_rivers(self, rivers: list) -> None:
        ends, values = [], []
        for feature, fine in rivers:
            points = np.asarray(feature.geometry, dtype=float)
            if self._radius is None:
                self._continuous(points[:, 0])
            else:
                points = _directions(points[:, 0], points[:, 1])
            levels = feature.surface_m
            for k, pair in enumerate(zip(levels[:-1], levels[1:], strict=True)):
                ends.append(points[k : k + 2])
                values.append((*pair, feature.width_m, fine))
        dimensions = 2 if self._radius is None else 3
        ends = np.asarray(ends, dtype=float).reshape(len(ends), 2, dimensions)
        values = np.asarray(values, dtype=float).reshape(len(values), 4)
        if (self._bed(values[:, :2]) < 0).any():
            raise ValueError("river surface is too low to encode a submerged bed")
        limit = np.minimum(2 * values[:, 2], self._bank_m)
        items, ends = self._copies(ends, limit)
        values, limit = values[items], limit[items]
        self._ends = ends
        self._surfaces = values[:, :2]
        self._half_width = values[:, 2] / 2
        self._limit = limit
        self._river_fine = values[:, 3].astype(bool)
        pad = limit + _TOLERANCE_M
        # Weights turn arc position into the gnomonic fraction the refinement interpolates along.
        self._weights = np.ones((len(ends), 2))
        if self._radius is not None and len(ends):
            middle = ends.sum(axis=1)
            axis = abs(middle).argmax(axis=1)
            row = np.arange(len(ends))
            self._weights = ends[row, :, axis] * np.sign(middle[row, axis])[:, None]
            half = np.linalg.norm(ends[:, 1] - ends[:, 0], axis=1) / 2
            pad = pad + self._radius * (1 - np.sqrt(np.maximum(1 - half**2, 0)))
        self._river_index = self._box_index(ends, pad)

    def _build_polygons(self, shapes: list) -> None:
        dimensions = 2 if self._radius is None else 3
        corners = max((len(s.vertices) for s, _ in shapes), default=3)
        vertices = np.zeros((len(shapes), corners, dimensions))
        for i, (shape, _) in enumerate(shapes):
            points = np.asarray(shape.vertices, dtype=float)[:, :dimensions].copy()
            if self._radius is None:
                self._continuous(points[:, 0])
            vertices[i, : len(points)] = points
            vertices[i, len(points) :] = points[-1]
        surface = np.asarray([s.surface_m for s, _ in shapes], dtype=float)
        if (self._bed(surface) < 0).any():
            raise ValueError("sea or lake surface is too low to encode a submerged bed")
        items, vertices = self._copies(vertices, np.full(len(shapes), self._bank_m))
        self._vertices = vertices
        self._level = surface[items]
        self._code = np.asarray(
            [_SEA if s.kind == "sea" else _LAKE for s, _ in shapes], dtype=np.uint8
        )[items]
        self._polygon_fine = np.asarray([fine for _, fine in shapes], dtype=bool)[items]
        following = np.roll(vertices, -1, axis=1)
        centre = vertices.mean(axis=1, keepdims=True)
        pad = np.full(len(vertices), self._bank_m + _TOLERANCE_M)
        if self._radius is None:
            step = following - vertices
            normals = _unit(np.stack((-step[..., 1], step[..., 0]), axis=-1))
            offsets = _dot(normals, vertices)
        else:
            normals = _unit(np.cross(vertices, following))
            offsets = np.zeros(vertices.shape[:2])
            centre = _unit(centre)
            cosine = np.clip(_dot(vertices, centre).min(axis=1, initial=1), -1, 1)
            pad = pad + self._radius * (1 - cosine)
        sign = np.where((_dot(normals, centre) - offsets).sum(axis=1) < 0, -1.0, 1.0)
        self._normals = normals * sign[:, None, None]
        self._offsets = offsets * sign[:, None]
        self._centres = centre[:, 0]
        self._polygon_index = self._box_index(vertices, pad)

    def _points(self, first: NDArray, second: NDArray) -> NDArray:
        if self._radius is not None:
            return _directions(first, second)
        if self._period is not None:
            first = first % self._period
        return np.stack((first, second), axis=-1)

    def _hits(self, points: NDArray) -> Iterator[tuple]:
        """Every (sample, constraint) within influence: distance, wet/bank reach, surface."""
        boxed = points * self._scale
        for sample, item in self._river_index.pairs(boxed):
            a, b = self._ends[item, 0], self._ends[item, 1]
            distance, from_a, to_b = _closest(points[sample], a, b, self._radius)
            near = distance < self._limit[item]
            sample, item = sample[near], item[near]
            weight = from_a[near] * self._weights[item, 1]
            t = weight / (weight + to_b[near] * self._weights[item, 0])
            start, end = self._surfaces[item, 0], self._surfaces[item, 1]
            yield (
                sample,
                distance[near],
                self._half_width[item],
                self._limit[item],
                start + t * (end - start),
                np.full(len(item), _RIVER, dtype=np.uint8),
                self._river_fine[item],
            )
        yield from self._polygon_hits(points, boxed)

    def _polygon_hits(self, points: NDArray, boxed: NDArray) -> Iterator[tuple]:
        """Polygons are convex: inside is wet; outside, only violated edges can be nearest."""
        candidates = []
        covered = np.full((2, len(points)), np.inf)  # wet surface already found: backbone, finer
        for sample, item in self._polygon_index.pairs(boxed):
            p = points[sample]
            side = (_dot(self._normals[item], p[:, None]) - self._offsets[item]) * self._scale
            inside = _every(side >= -_TOLERANCE_M)
            near = _every(side > -self._bank_m)
            if self._radius is not None:
                front = _dot(p, self._centres[item]) > 0
                inside &= front
                near &= front
            fine = self._polygon_fine[item].astype(np.intp)
            np.minimum.at(covered, (fine[inside], sample[inside]), self._level[item[inside]])
            outside = near & ~inside
            candidates.append((sample[outside], item[outside], side[outside] < 0))
            yield self._polygon_hit(sample[inside], item[inside], np.zeros(inside.sum()))
        covered[1] = covered.min(axis=0)
        for sample, item, violated in candidates:
            # A bank cannot dig below a bed at the same or a lower surface, so skip those.
            used = self._level[item] < covered[self._polygon_fine[item].astype(np.intp), sample]
            sample, item, violated = sample[used], item[used], violated[used]
            row, edge = np.nonzero(violated)
            a = self._vertices[item[row], edge]
            b = self._vertices[item[row], (edge + 1) % self._vertices.shape[1]]
            distance = np.full(len(item), np.inf)
            np.minimum.at(distance, row, _closest(points[sample[row]], a, b, self._radius)[0])
            near = distance < self._bank_m
            yield self._polygon_hit(sample[near], item[near], distance[near])

    def _polygon_hit(self, sample: NDArray, item: NDArray, distance: NDArray) -> tuple:
        return (
            sample,
            distance,
            np.zeros(len(item)),
            np.full(len(item), self._bank_m),
            self._level[item],
            self._code[item],
            self._polygon_fine[item],
        )

    def apply(self, first: NDArray, second: NDArray, height: NDArray) -> NDArray[np.float64]:
        """Lower encoded height fractions at metres (flat) or lon/lat degrees (sphere)."""
        first, second, height = np.broadcast_arrays(
            np.asarray(first, dtype=float),
            np.asarray(second, dtype=float),
            np.asarray(height, dtype=float),
        )
        x, y, ground = first.ravel(), second.ravel(), height.ravel()
        coarse, finer = ground.copy(), ground.copy()
        for start in range(0, ground.size, _BATCH):
            points = self._points(x[start : start + _BATCH], y[start : start + _BATCH])
            for sample, distance, wet, limit, surface, _, fine in self._hits(points):
                sample = sample + start
                raw = ground[sample]
                bed = self._bed(surface) / 65535
                t = np.clip((distance - wet) / (limit - wet), 0, 1)
                lowered = bed + (raw - bed) * (t * t * (3 - 2 * t))
                lowered = np.minimum(np.where(distance <= wet + _TOLERANCE_M, bed, lowered), raw)
                np.minimum.at(coarse, sample[~fine], lowered[~fine])
                np.minimum.at(finer, sample[fine], lowered[fine])
        touched = np.flatnonzero(finer < ground)
        if touched.size:
            gap = anchor_distance_m(self._world, x[touched], y[touched])
            taper = np.where(gap < _ANCHOR_M, 0.0, np.minimum(gap, 1))
            raw, lowered = ground[touched], finer[touched]
            tapered = np.where(taper >= 1, lowered, raw - (raw - lowered) * taper)
            coarse[touched] = np.minimum(coarse[touched], tapered)
        return coarse.reshape(height.shape)

    def sample(self, first: NDArray, second: NDArray) -> tuple[NDArray[np.uint8], NDArray]:
        """Physical category (0 dry, 1 sea, 2 lake, 3 river) and surface in metres (NaN dry)."""
        first, second = np.broadcast_arrays(
            np.asarray(first, dtype=float), np.asarray(second, dtype=float)
        )
        x, y = first.ravel(), second.ravel()
        surfaces = np.full((3, x.size), np.inf)
        for start in range(0, x.size, _BATCH):
            points = self._points(x[start : start + _BATCH], y[start : start + _BATCH])
            for sample, distance, wet, _, surface, code, _ in self._hits(points):
                used = distance <= wet + _TOLERANCE_M
                np.minimum.at(surfaces, (code[used] - 1, sample[used] + start), surface[used])
        present = np.isfinite(surfaces)
        winner = present.argmax(axis=0)
        wet = present.any(axis=0)
        category = np.where(wet, winner + 1, 0).astype(np.uint8)
        level = np.where(wet, surfaces[winner, np.arange(x.size)], math.nan)
        return category.reshape(first.shape), level.reshape(first.shape)
