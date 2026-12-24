"""Pointwise terrain conditioning from canonical water geometry; no I/O, no random state."""

import math
from collections.abc import Callable, Iterator
from functools import lru_cache

import numpy as np
from numpy.typing import NDArray

from pixel_world.overview import anchor_distance_m
from pixel_world.water_refinement import MIN_HALF_M, CellState, RefinedWater, root_cells
from pixel_world.world import WorldDefinition
from pixel_world.world_water import WorldBackbone, generate_backbone

_SEA, _LAKE, _RIVER = 1, 2, 3
_SHORE = 4  # marks a distance to a lake from outside it: dry ground
_PLAIN_M = 24.0  # from a lake or a river over which a raised bank starts to be like other ground
# Dry ground this close to a lake is level with it; displaced neighbours are rarely 3 m apart.
_BRINK_M = 4.0
_SHELF_M = 24.0  # from its shore over which the bed of a lake slopes down to its depth
_BATCH = 32_768
_PAIRS = 1 << 18  # candidates expanded at once: bounds memory however dense the geometry is
_TILES_M = (8.0, 16.0, 32.0)  # samples this close share one cull of the shorelines around them
_SHARED = 16  # widen the tile until it holds about this many samples, to repay its cull
_SNUG_M = 1e-3  # wet boxes leave room for the tolerance, not for banks
_TOLERANCE_M = 1e-6  # shared polygon edges and wet rims must not flicker on roundoff
_ANCHOR_M = 1e-6  # a sample centre computed in floating point is still the anchor itself
_MIN_HALF_M = MIN_HALF_M  # finer channels are routed to stay clear of anchors by the same rule
_MAX_STRETCH = 8.0  # carrier metres per real metre; bounds where that rule is looked for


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


def _spans(start: NDArray, count: NDArray) -> Iterator[tuple[NDArray, NDArray]]:
    """(row, position) for every position in each row's span, about _PAIRS at a time."""
    total = np.cumsum(count)
    if not len(total):
        return
    cuts = np.searchsorted(total, np.arange(_PAIRS, total[-1], _PAIRS))
    bounds = np.unique(np.concatenate(([0], cuts, [len(count)])))
    for begin, end in zip(bounds[:-1], bounds[1:], strict=True):
        length = count[begin:end]
        row = np.repeat(np.arange(begin, end), length)
        offset = np.repeat(start[begin:end] - np.cumsum(length) + length, length)
        yield row, np.arange(len(row)) + offset


def _listed(rows: NDArray, table: NDArray) -> NDArray:
    """Which rows occur in table. Looked up by a weighted sum and then compared exactly, so a
    collision can only report a row as absent, never a wrong one as present."""
    if not len(table):
        return np.zeros(len(rows), dtype=bool)

    def mix(values: NDArray) -> NDArray:
        return sum(values[:, k] * math.sqrt(2 * k + 3) for k in range(values.shape[1]))

    sums = mix(table)
    order = np.argsort(sums, kind="stable")
    found = order[np.minimum(np.searchsorted(sums[order], mix(rows)), len(table) - 1)]
    return _every(rows == table[found])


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
        """Matching (point, item) indices whose boxes contain the point, in bounded chunks."""
        for size, keys, owners in self.levels:
            wanted = self._key(np.floor(points / size).astype(np.int64))
            start = np.searchsorted(keys, wanted, "left")
            count = np.searchsorted(keys, wanted, "right") - start
            for point, position in _spans(start, count):
                item = owners[position]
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
    """Lower terrain to physical water; raise lake shores to it and lake beds near the shore.

    Only finer geometry and what is raised are tapered at overview anchors.

    Water geometry is saved on the carrier; every position is displaced onto it before any
    distance is measured, so widths and banks are carrier metres. A river is nevertheless wet
    within _MIN_HALF_M of its course in the world, or thin reaches would break up in pixels.
    """

    def __init__(
        self,
        base: WorldBackbone,
        water: RefinedWater | None = None,
        cells: tuple[CellState, ...] | None = None,
    ) -> None:
        if water is not None and water.model_id != base.model_id:
            raise ValueError("refined water belongs to a different hydrology model")
        self._world = world = base.world
        self.displacement = base.displacement
        self._radius = world.radius_m if world.geometry == "sphere" else None
        self._scale = self._radius or 1.0
        self._period = world.width_m if world.boundary == "wrap_x" else None
        self._bank_m = float(base.settings.to_dict()["max_bank_span_m"])
        extent = 2 * self._radius if self._radius else max(world.width_m, world.height_m)
        # Coarser only where tile keys would overflow.
        self._tiles = tuple(max(size, extent / 2**19) for size in _TILES_M)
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

    def _crest(self, surface: NDArray) -> NDArray:
        """Lowest encoded step that is not below the surface."""
        world = self._world
        return np.ceil((surface - world.height_min_m) * 65535 / world.height_range_m)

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
        low = vertices.min(axis=1) * self._scale - pad[:, None]
        high = vertices.max(axis=1) * self._scale + pad[:, None]
        cell = 1.0
        if len(low):
            # Bins from the smallest item up: small lakes must not share the bins of a coarse sea.
            smallest = float((high - low).max(axis=1).min())
            cell = max(cell, smallest, float(max(abs(low).max(), abs(high).max())) / 2**19)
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
        # Where a sample can still be wet, or a raised lake bank slopes down to the river.
        reach = np.maximum(limit, _MIN_HALF_M * _MAX_STRETCH)
        reach = np.maximum(reach, values[:, 2] / 2 + _PLAIN_M)
        items, ends = self._copies(ends, reach)
        values, limit, reach = values[items], limit[items], reach[items]
        self._reach = reach
        self._ends = ends
        self._surfaces = values[:, :2]
        self._half_width = values[:, 2] / 2
        self._limit = limit
        self._river_fine = values[:, 3].astype(bool)
        pad = reach + _TOLERANCE_M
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
        """Convex sea and lake polygons: inside them is wet."""
        dimensions = 2 if self._radius is None else 3
        # A fan of quadrilaterals: one rounded lake must not pad every polygon to its corner
        # count. The diagonals are shared inside one water body, so they are no shore.
        pieces = []
        for shape, fine in shapes:
            shore = set(shape.vertices)  # the parts of a fine lake also have corners inside it
            for part in shape.convex:
                last = len(part) - 1
                fan = [part]
                if last > 3:
                    fan = [
                        [part[i] for i in (0, k, k + 1, min(k + 2, last))]
                        for k in range(1, last, 2)
                    ]
                pieces += [(outline, shape, fine, shore) for outline in fan]
        corners = max((len(outline) for outline, *_ in pieces), default=3)
        vertices = np.zeros((len(pieces), corners, dimensions))
        rim = np.zeros((len(pieces), corners), dtype=bool)
        for i, (outline, _, _, shore) in enumerate(pieces):
            points = np.asarray(outline, dtype=float)[:, :dimensions].copy()
            if self._radius is None:
                self._continuous(points[:, 0])
            vertices[i, : len(points)] = points
            vertices[i, len(points) :] = points[-1]
            rim[i, : len(points)] = [corner in shore for corner in outline]
            rim[i, len(points) :] = rim[i, len(points) - 1]
        shapes = [(shape, fine) for _, shape, fine, _ in pieces]
        surface = np.asarray([s.surface_m for s, _ in shapes], dtype=float)
        if (self._bed(surface) < 0).any():
            raise ValueError("sea or lake surface is too low to encode a submerged bed")
        reach = self._bank_m + 2 * self._tiles[-1]  # a tile centre lies this much beyond a sample
        items, vertices = self._copies(vertices, np.full(len(shapes), reach))
        self._vertices = vertices
        self._level = surface[items]
        self._code = np.asarray(
            [_SEA if s.kind == "sea" else _LAKE for s, _ in shapes], dtype=np.uint8
        )[items]
        self._polygon_fine = np.asarray([fine for _, fine in shapes], dtype=bool)[items]
        following = np.roll(vertices, -1, axis=1)
        centre = vertices.mean(axis=1, keepdims=True)
        bulge = np.zeros(len(vertices))
        if self._radius is None:
            step = following - vertices
            normals = _unit(np.stack((-step[..., 1], step[..., 0]), axis=-1))
            offsets = _dot(normals, vertices)
        else:
            normals = _unit(np.cross(vertices, following))
            offsets = np.zeros(vertices.shape[:2])
            centre = _unit(centre)
            cosine = np.clip(_dot(vertices, centre).min(axis=1, initial=1), -1, 1)
            bulge = self._radius * (1 - cosine)
        sign = np.where((_dot(normals, centre) - offsets).sum(axis=1) < 0, -1.0, 1.0)
        self._normals = normals * sign[:, None, None]
        self._offsets = offsets * sign[:, None]
        self._centres = centre[:, 0]
        self._polygon_index = self._box_index(vertices, bulge + _SNUG_M)
        _, name = np.unique([s.feature_id for s, _ in shapes], return_inverse=True)
        self._build_shores(vertices, following, sign, centre, rim[items], name[items])

    def _build_shores(
        self,
        vertices: NDArray,
        following: NDArray,
        sign: NDArray,
        centre: NDArray,
        rim: NDArray,
        name: NDArray,
    ) -> None:
        """Index the edges banks can be measured from: those not shared inside one water body.

        An edge with solid polygons of one body on both sides lies inside their union, so it
        is never the nearest point of that union. Keeping such an edge only costs time.
        """
        count, corners = vertices.shape[:2]
        real = (vertices != following).any(axis=2)
        depth = (_dot(self._normals, centre) - self._offsets) * self._scale
        solid = real.any(axis=1) & _every((depth > _SNUG_M) | ~real)
        keep = real & rim & np.roll(rim, -1, axis=1)
        keep[:, 0] |= ~real.any(axis=1)  # a collapsed polygon still has a bank around its point
        forward = (sign > 0)[:, None, None]
        a = np.where(forward, vertices, following).reshape(count * corners, vertices.shape[2])
        b = np.where(forward, following, vertices).reshape(a.shape)
        # A sea is one body, a lake each: their order is the same whatever other water is known.
        lake = self._code == _LAKE
        levels, group = np.unique(
            np.stack((self._level, self._polygon_fine, lake, np.where(lake, name, 0)), axis=1),
            axis=0,
            return_inverse=True,
        )
        owner = np.repeat(np.arange(count), corners)
        group = group.reshape(count)[owner]
        solid = solid[owner]

        shared = solid & _listed(
            np.column_stack((group, a, b)), np.column_stack((group, b, a))[solid]
        )
        used = keep.ravel() & ~shared
        self._shore = np.stack((a[used], b[used]), axis=1)
        if self._radius is not None:
            normal = _unit(np.cross(a[used], b[used]))
            # The arc's plane and the two planes that bound its ends, once per edge.
            self._shore_planes = np.stack(
                (normal, np.cross(normal, a[used]), np.cross(b[used], normal)), axis=1
            )
        self._shore_group = group[used]
        self._group_level, self._group_fine = levels[:, 0], levels[:, 1].astype(bool)
        self._group_code = np.where(levels[:, 2] == 1, _SHORE, 0).astype(np.uint8)
        reach = self._bank_m + 2 * self._tiles[-1]
        pad = np.full(len(self._shore), reach + _TOLERANCE_M)
        if self._radius is not None:
            half = np.linalg.norm(self._shore[:, 1] - self._shore[:, 0], axis=1) / 2
            pad = pad + self._radius * (1 - np.sqrt(np.maximum(1 - half**2, 0)))
        self._shore_index = self._box_index(self._shore, pad)

    def _widen(
        self,
        points: NDArray,
        ends: NDArray,
        fraction: NDArray,
        distance: NDArray,
        half_width: NDArray,
        x: NDArray,
        y: NDArray,
    ) -> None:
        """Count as on the course what lies within _MIN_HALF_M of it in the world.

        `fraction` places the nearest point along the chord from end to end.
        """
        thin = np.flatnonzero((distance > half_width) & (distance < _MIN_HALF_M * _MAX_STRETCH))
        if not thin.size:
            return
        a, b = ends[thin, 0], ends[thin, 1]
        nearest = a + fraction[thin, None] * (b - a)
        if self._radius is not None:
            nearest = _unit(nearest)
        away = _unit(points[thin] - nearest)
        stretch = self.displacement.stretch(x[thin], y[thin], points[thin], away)
        distance[thin[distance[thin] <= _MIN_HALF_M * stretch]] = 0

    def _hits(self, points: NDArray, x: NDArray, y: NDArray, banks: bool = True) -> Iterator[tuple]:
        """Every (sample, constraint) within influence: distance, wet/bank reach, surface.

        `points` are the carrier points of the positions x, y.
        """
        boxed = points * self._scale
        for sample, item in self._river_index.pairs(boxed):
            a, b = self._ends[item, 0], self._ends[item, 1]
            distance, from_a, to_b = _closest(points[sample], a, b, self._radius)
            near = distance < self._reach[item]
            sample, item, from_a, to_b = sample[near], item[near], from_a[near], to_b[near]
            weight = from_a * self._weights[item, 1]
            t = weight / (weight + to_b * self._weights[item, 0])
            distance = distance[near]
            self._widen(
                points[sample],
                self._ends[item],
                from_a / (from_a + to_b),  # t is gnomonic: for the surface, not the nearest point
                distance,
                self._half_width[item],
                x[sample],
                y[sample],
            )
            start, end = self._surfaces[item, 0], self._surfaces[item, 1]
            yield (
                sample,
                distance,
                self._half_width[item],
                self._limit[item],
                start + t * (end - start),
                np.full(len(item), _RIVER, dtype=np.uint8),
                self._river_fine[item],
                None,
            )
        covered = np.full((2, len(points)), np.inf)  # wet surface already found: backbone, finer
        for sample, item in self._polygon_index.pairs(boxed):
            p = points[sample]
            side = (_dot(self._normals[item], p[:, None]) - self._offsets[item]) * self._scale
            inside = _every(side >= -_TOLERANCE_M)
            if self._radius is not None:
                inside &= _dot(p, self._centres[item]) > 0
            sample, item = sample[inside], item[inside]
            fine = self._polygon_fine[item]
            np.minimum.at(covered, (fine.astype(np.intp), sample), self._level[item])
            yield self._shape_hit(
                sample, np.zeros(len(item)), self._level[item], self._code[item], fine
            )
        if banks:
            covered[1] = covered.min(axis=0)
            yield from self._bank_hits(points, boxed, covered)

    def _metres(self, a: NDArray, b: NDArray) -> NDArray:
        chord = np.sqrt(_dot(a - b, a - b))
        if self._radius is None:
            return chord
        return 2 * self._radius * np.arcsin(np.minimum(chord / 2, 1))

    def _shore_distance(self, p: NDArray, edge: NDArray) -> NDArray:
        """The distance of _closest, several times cheaper on the sphere, for the many shores."""
        a, b = self._shore[edge, 0], self._shore[edge, 1]
        if self._radius is None:
            return _closest(p, a, b, None)[0]
        planes = self._shore_planes[edge]
        off, past_a, short_of_b = (_dot(p, planes[:, k]) for k in range(3))
        between = (past_a >= 0) & (short_of_b >= 0) & (past_a + short_of_b > 0)
        chord = np.sqrt(np.minimum(_dot(p - a, p - a), _dot(p - b, p - b)))
        sine = np.where(between, abs(off), chord / 2)
        return np.where(between, 1, 2) * self._radius * np.arcsin(np.minimum(sine, 1))

    def _bank_hits(self, points: NDArray, boxed: NDArray, covered: NDArray) -> Iterator[tuple]:
        """Distances to shorelines. Neighbouring samples first discard, together, every edge
        that cannot be the nearest of its body for any of them."""
        if not len(self._shore):
            return
        # A bank cannot dig below a bed already found at the same or a lower surface, but the bed
        # of a lake slopes down from its own shore.
        lakes = self._group_level[self._group_code == _SHORE].min(initial=np.inf)
        need = np.flatnonzero((covered[0] > self._group_level.min()) | (covered[0] == lakes))
        if not need.size:
            return
        for width in self._tiles:  # any width gives the same result, only at a different cost
            cells = np.floor(boxed[need] / width).astype(np.int64)
            _, tile = np.unique(_Index._key(cells), return_inverse=True)
            size = np.bincount(tile)
            if need.size >= _SHARED * len(size):
                break
        if need.size < 2 * len(size):  # nothing to share: a cull would only repeat the lookup
            for row, edge in self._shore_index.pairs(boxed[need]):
                yield self._banks(points, covered, need[row], edge)
            return
        centre = np.stack(
            [np.bincount(tile, weights=column) / size for column in points[need].T], axis=1
        )
        if self._radius is not None:
            centre = _unit(centre)
        radius = np.zeros(len(size))
        np.maximum.at(radius, tile, self._metres(points[need], centre[tile]))
        tiles, edges = [np.empty(0, np.int64)], [np.empty(0, np.int64)]
        for block, edge in self._shore_index.pairs(centre * self._scale):
            distance = self._shore_distance(centre[block], edge)
            near = distance - radius[block] < self._bank_m
            block, edge, distance = block[near], edge[near], distance[near]
            body = block * len(self._group_level) + self._shore_group[edge]
            bodies, body = np.unique(body, return_inverse=True)
            nearest = np.full(len(bodies), np.inf)
            np.minimum.at(nearest, body, distance)
            useful = distance <= nearest[body] + 2 * radius[block] + _TOLERANCE_M
            tiles.append(block[useful])
            edges.append(edge[useful])
        tiles, edges = np.concatenate(tiles), np.concatenate(edges)
        order = np.lexsort((self._shore_group[edges], tiles))
        tiles, edges = tiles[order], edges[order]
        start = np.searchsorted(tiles, tile, "left")
        count = np.searchsorted(tiles, tile, "right") - start
        for row, position in _spans(start, count):
            yield self._banks(points, covered, need[row], edges[position])

    def _banks(self, points: NDArray, covered: NDArray, sample: NDArray, edge: NDArray) -> tuple:
        group = self._shore_group[edge]
        level, fine = self._group_level[group], self._group_fine[group]
        surface = covered[fine.astype(np.intp), sample]
        used = (level < surface) | ((level == surface) & (self._group_code[group] == _SHORE))
        sample = sample[used]
        distance = self._shore_distance(points[sample], edge[used])
        near = distance < self._bank_m
        body = group[used][near]
        return self._shape_hit(
            sample[near],
            distance[near],
            self._group_level[body],
            self._group_code[body],  # sample() never asks for banks
            self._group_fine[body],
            body,
        )

    def _shape_hit(
        self,
        sample: NDArray,
        distance: NDArray,
        level: NDArray,
        code: NDArray,
        fine: NDArray,
        body: NDArray | None = None,
    ) -> tuple:
        wet = np.zeros(len(sample))
        return sample, distance, wet, np.full(len(sample), self._bank_m), level, code, fine, body

    def apply(
        self,
        first: NDArray,
        second: NDArray,
        height: NDArray,
        carrier: NDArray | None = None,
        category: NDArray[np.uint8] | None = None,
        texture: Callable[[NDArray], NDArray] | None = None,
    ) -> NDArray[np.float64]:
        """Fit encoded height fractions at metres (flat) or lon/lat degrees (sphere) to the water.

        `carrier` reuses `displacement.carrier(first, second)` of the same flattened positions.
        `category`, of the same shape, receives what sample would answer, from this evaluation.
        `texture` gives the finest detail in `height` at flat indices; lake banks add what of it
        is positive, so that they are neither smooth nor below the lake.
        """
        first, second, height = np.broadcast_arrays(
            np.asarray(first, dtype=float),
            np.asarray(second, dtype=float),
            np.asarray(height, dtype=float),
        )
        x, y, ground = first.ravel(), second.ravel(), height.ravel()
        result, codes = np.empty(ground.size), np.empty(ground.size, np.uint8)
        for start in range(0, ground.size, _BATCH):
            part = slice(start, start + _BATCH)
            points = (
                self.displacement.carrier(x[part], y[part]) if carrier is None else carrier[part]
            )
            result[part], codes[part] = self._shaped(
                points, x[part], y[part], ground[part], texture, start
            )
        if category is not None:
            category[...] = codes.reshape(category.shape)
        return result.reshape(height.shape)

    def _shaped(
        self,
        points: NDArray,
        x: NDArray,
        y: NDArray,
        ground: NDArray,
        texture: Callable[[NDArray], NDArray] | None,
        start: int,
    ) -> tuple:
        """Heights and categories of one batch: lowered to every water, then raised at lakes."""
        # What an overview anchor keeps, and what the ground is a metre away from it.
        coarse, shaped = ground.copy(), ground.copy()
        code_at = np.full(ground.size, _SHORE, np.uint8)
        shores, (shore_at, river_at, level_at) = [], np.full((3, ground.size), math.inf)
        for sample, distance, wet, limit, surface, code, fine, body in self._hits(points, x, y):
            # The lowest code wins: sea, lake, river; the banks of a sea are 0.
            used = (code > 0) & (distance <= wet + _TOLERANCE_M)
            np.minimum.at(code_at, sample[used], code[used])
            used &= code == _LAKE
            np.minimum.at(level_at, sample[used], surface[used])
            shore, river = code == _SHORE, code == _RIVER
            np.minimum.at(river_at, sample[river], (distance - wet)[river])
            if shore.any():
                np.minimum.at(shore_at, sample[shore], distance[shore])
                shores.append((sample[shore], body[shore], distance[shore], surface[shore]))
                used = ~(shore & fine)  # banks of new lakes are only blended, below
                sample, distance, wet, limit = (v[used] for v in (sample, distance, wet, limit))
                surface, shore, fine = surface[used], shore[used], fine[used]
            raw = ground[sample]
            # Dry ground meets a lake at its surface, or it would dip before it rises.
            bed = np.where(shore, self._crest(surface), self._bed(surface)) / 65535
            t = np.clip((distance - wet) / (limit - wet), 0, 1)
            rise = t * t * (3 - 2 * t)
            lowered = bed + (raw - bed) * rise
            lowered = np.minimum(np.where(distance <= wet + _TOLERANCE_M, bed, lowered), raw)
            np.minimum.at(coarse, sample[~fine], lowered[~fine])
            np.minimum.at(shaped, sample[~shore], lowered[~shore])
        change, share_at = np.zeros((2, ground.size))
        if shores:
            sample, distance, surface = self._nearest_shores(shores)
            change, share_at = self._blend(sample, distance, surface, shaped)
        dry = code_at == _SHORE
        lift = np.maximum(change, 0)
        shaped += np.where(code_at == _LAKE, 0, np.minimum(change, 0))
        near = np.flatnonzero((shore_at < self._bank_m) & dry)
        # Pixels at the shore stay level with the lake even at an outlet.
        t = np.clip(np.stack((shore_at[near] - _BRINK_M, river_at[near])) / _PLAIN_M, 0, 1)
        away, aside = t * t * (3 - 2 * t)
        # The bank slopes down to a river beside it, except where the river meets the lake.
        added = lift[near] * (1 - away * (1 - aside))
        if texture is not None:
            added += share_at[near] * away * aside * np.maximum(texture(start + near), 0)
        shaped[near] += added
        # In a lake its own shore is the nearest, but that of another may be higher.
        under = np.flatnonzero((shore_at < _SHELF_M) & (code_at == _LAKE))
        t = shore_at[under] / _SHELF_M
        rise = np.maximum(self._bed(level_at[under]) / 65535 - shaped[under], 0)
        shaped[under] += rise * (1 - t * t * (3 - 2 * t))
        touched = np.flatnonzero(shaped != coarse)
        taper = self._taper(x[touched], y[touched])
        kept, full = coarse[touched], shaped[touched]
        shaped[touched] = np.where(taper >= 1, full, kept + (full - kept) * taper)
        return shaped, np.where(dry, 0, code_at)

    @staticmethod
    def _nearest_shores(shores: list) -> tuple:
        """Sample, distance and level once per sample and lake, in the order of the lakes."""
        sample, body, distance, surface = map(np.concatenate, zip(*shores, strict=True))
        if (np.diff(sample * (body.max(initial=0) + 1) + body) < 0).any():  # often in order
            order = np.lexsort((body, sample))
            sample, body, distance, surface = (v[order] for v in (sample, body, distance, surface))
        first = np.flatnonzero(np.diff(sample, prepend=-1) | np.diff(body, prepend=-1))
        return sample[first], np.minimum.reduceat(distance, first), surface[first]

    def _blend(
        self, sample: NDArray, distance: NDArray, surface: NDArray, height: NDArray
    ) -> tuple:
        """Change of the height towards the lakes around, and their share in the result.

        The ground has weight 1. The weight of a lake falls smoothly from beyond all others at its
        shore to 0 where its bank ends, so no edge shows where the banks of two lakes meet.
        """
        t = np.clip((distance - _BRINK_M) / (self._bank_m - _BRINK_M), 0, 1)
        far = t * t * (3 - 2 * t)
        # On the brinks of two lakes at once the nearer one decides.
        weight = (1 - far) / (far + 1e-9 * (distance / _BRINK_M) ** 4 + 1e-15)
        pull = weight * (self._crest(surface) / 65535 - height[sample])
        total = 1 + np.bincount(sample, weight, minlength=height.size)
        return np.bincount(sample, pull, minlength=height.size) / total, 1 - 1 / total

    def _taper(self, x: NDArray, y: NDArray) -> NDArray:
        """0 at an overview anchor, 1 from a metre away."""
        gap = anchor_distance_m(self._world, x, y)
        return np.where(gap < _ANCHOR_M, 0.0, np.minimum(gap, 1))

    def sample(self, first: NDArray, second: NDArray) -> tuple[NDArray[np.uint8], NDArray]:
        """Physical category (0 dry, 1 sea, 2 lake, 3 river) and surface in metres (NaN dry)."""
        first, second = np.broadcast_arrays(
            np.asarray(first, dtype=float), np.asarray(second, dtype=float)
        )
        x, y = first.ravel(), second.ravel()
        surfaces = np.full((3, x.size), np.inf)
        for start in range(0, x.size, _BATCH):
            at = x[start : start + _BATCH], y[start : start + _BATCH]
            points = self.displacement.carrier(*at)
            hits = self._hits(points, *at, banks=False)
            for sample, distance, wet, _, surface, code, *_ in hits:
                used = distance <= wet + _TOLERANCE_M
                np.minimum.at(surfaces, (code[used] - 1, sample[used] + start), surface[used])
        present = np.isfinite(surfaces)
        winner = present.argmax(axis=0)
        wet = present.any(axis=0)
        category = np.where(wet, winner + 1, 0).astype(np.uint8)
        level = np.where(wet, surfaces[winner, np.arange(x.size)], math.nan)
        return category.reshape(first.shape), level.reshape(first.shape)
