"""Biome layers of a saved world, for a region or the whole-world overview; no I/O.

Moisture and snow are artistic proxies, not a climate model.
"""

import heapq
import math
from functools import lru_cache

import numpy as np
from numpy.typing import NDArray

from pixel_world.conditioning import (
    _BATCH,
    _TOLERANCE_M,
    _closest,
    _directions,
    _dot,
    _Index,
    _listed,
    _unit,
    water_model,
)
from pixel_world.noise import gradient_noise
from pixel_world.overview import ROW_BATCH, anchor_distance_m, sample_positions
from pixel_world.regional import Region, _positions, _terrain_field
from pixel_world.seeds import step_rng
from pixel_world.water_refinement import CellState, RefinedWater
from pixel_world.world import WorldDefinition
from pixel_world.world_water import WorldBackbone

SLOPE_LAYER = "slope.png"
MOISTURE_LAYER = "moisture.png"
BIOME_LAYER = "biome.png"
PREVIEW_LAYER = "biome-preview.png"

# IDs of biome.png; the first matching rule wins: water, rock, snow, wetland, tundra, forest,
# desert, savanna, steppe, grassland.
WATER, GRASSLAND, FOREST, WETLAND, ROCK, SNOW, DESERT, TUNDRA, SAVANNA, STEPPE = range(10)
BIOMES = {
    WATER: "water",
    GRASSLAND: "grassland",
    FOREST: "forest",
    WETLAND: "wetland",
    ROCK: "rock",
    SNOW: "snow",
    DESERT: "desert",
    TUNDRA: "tundra",
    SAVANNA: "savanna",
    STEPPE: "steppe",
}
COLOURS = (  # of biome-preview.png, by ID
    (38, 108, 214),
    (182, 196, 118),
    (70, 114, 72),
    (130, 166, 136),
    (146, 134, 122),
    (242, 245, 248),
    (222, 198, 140),
    (166, 164, 148),
    (186, 168, 66),
    (206, 206, 150),
)
# Rock: natural slope of at least this, from samples ROCK_STEP_M to each side (16 m apart). Over a
# metre the fine detail alone decides, and rock comes out as scattered dashes.
ROCK_SLOPE_DEG = 7.0
ROCK_STEP_M = 8
# Wetland reaches this far from fresh water where the climate is as moist as WET_MOISTURE, and
# further or less far by WETLAND_GAIN_M per unit of climate. Noise of the octaves (lattice spacing
# in metres, weight) then widens the strip and breaks it off; it never passes WATER_REACH_M.
# The same noise shapes the moisture that water adds, so forest beside water widens and breaks off
# with the wetland.
WETLAND_WIDTH_M = 32.0
WETLAND_GAIN_M = 200.0
WETLAND_MOST_M = 64.0  # before the noise; without it, wet zones showed the smooth outline of 128 m
# one or two octaves leave the edge of the strip straight for tens of metres
WETLAND_OCTAVES = ((96.0, 0.9), (40.0, 0.6), (16.0, 0.4), (6.0, 0.2))
WETLAND_STREAM = "world.biomes.wetland"
WETLAND_SLOPE_DEG = 10.0  # the 1 m detail alone tilts many shores past 5, which left speckle
WET_MOISTURE = 0.6  # wetland and forest
_SHADE_EXAGGERATION = 1.5  # of the preview's hillshade; the same for every region
# The overview's hillshade takes the whole height range as this many metres of relief per pixel.
_OVERVIEW_RELIEF = 60.0

SNOW_STREAM = "world.biomes.snow"
SNOW_LINE_DEG = 66.5
SEASON_SHIFT_DEG = 10.0
# Northern-hemisphere names: how far the north snow line lies poleward of SNOW_LINE_DEG. The south
# one lies as far the other way. A season changes snow only.
SEASONS = {"spring": 0.0, "summer": SEASON_SHIFT_DEG, "autumn": 0.0, "winter": -SEASON_SHIFT_DEG}
# Latitude edges (snow, tundra) are moved by fractal noise on the unit direction: each octave has
# a quarter of the height and of the lattice spacing of the one before, so an edge is ragged at
# every scale. The sum of all heights stays within the edge's bound.
SNOW_OFFSET_DEG = 10.0
_EDGE_SPACING = 1.8  # lattice spacing of an octave as an arc, in units of its height
_EDGE_FINEST_M = 7.0

# On spheres the band value t is abs(latitude) plus an offset within BAND_OFFSET_DEG; height plays
# no part. Moisture adds BAND_MOISTURE (degrees of t, added moisture; linear between, constant
# beyond). Tundra lies where t reaches TUNDRA_DEG, desert on dry ground where t is below DESERT_DEG.
BAND_STREAM = "world.biomes.bands"
BAND_OFFSET_DEG = 8.0
BAND_MOISTURE = ((0, 10, 25, 40, 50, 65), (0.22, 0.15, -0.20, 0.0, 0.08, 0.0))
# BAND_MOISTURE reads this many octaves of the offset; the finer ones move moisture by under 0.001
# and cost more than half of the noise.
_BAND_OCTAVES = 4
_BAND_FINE_DEG = BAND_OFFSET_DEG / 4**_BAND_OCTAVES  # bound of the octaves left out
TUNDRA_DEG = 56.0
# poleward of this, a belt of steppe or grassland keeps sand away from the tundra
DESERT_DEG = 45.0
DESERT_MOISTURE = 0.30  # desert below this
# What no other rule takes is open land: savanna where t is below SAVANNA_DEG, else steppe where
# moisture is below STEPPE_MOISTURE, on flat worlds too, else grassland.
SAVANNA_DEG = 30.0
STEPPE_MOISTURE = 0.42

CLIMATE_STREAM = "world.biomes.moisture"
# Lattice spacing of each climate octave: the world's long axis (or cube-face edge) divided by a
# number of cells, or a fixed length in metres; then the weight of its noise in [-1, 1].
# The short octaves roughen the edges of patches. On a map with kilometres between samples they
# are grain, so together they weigh at most 0.17.
CLIMATE_CELLS = ((4, 0.50), (16, 0.40))
CLIMATE_LENGTHS_M = ((4096.0, 0.04), (512.0, 0.07), (128.0, 0.04), (32.0, 0.015), (8.0, 0.005))
WATER_REACH_M = 128.0  # the context query_water adds around its windows
WATER_WEIGHT = 0.4

# Dryness: the cost of the cheapest way over land from the sea, per backbone cell. A way costs
# its length plus DRY_CLIMB_M for climbing the whole height range; DRY_FULL_M is fully dry.
# Worlds smaller than DRY_WORLD_M are dry in proportion, or their hills would make deserts.
DRYNESS_WEIGHT = 0.5  # 0.35 hardly showed beside the spread of the climate noise
DRY_CLIMB_M = 16_000_000.0
DRY_FULL_M = 3_500_000.0
DRY_WORLD_M = 4_000_000.0
_NOISE_BATCH = 16_384
_ANCHOR_M = 1e-6  # as in conditioning: a computed sample centre is still the anchor itself
# A turn by 73 degrees about a skew axis. Its powers never bring a lattice plane back onto a
# map axis, and no two octaves share a lattice.
_TURN = np.array(((6, 2, 3), (2, 3, -6), (-3, 6, 2))) / 7


def snow_lines(season: str) -> tuple[float, float]:
    """The north and south snow lines of a season, in degrees from the equator."""
    return SNOW_LINE_DEG + SEASONS[season], SNOW_LINE_DEG - SEASONS[season]


def check_region_biomes(world: WorldDefinition, biomes: bool, season: str = "spring") -> None:
    """Reject an unsupported request before any generation or write."""
    if season not in SEASONS:
        raise ValueError(f"unknown season {season!r}; use {', '.join(SEASONS)}")
    if season != "spring":
        if not biomes:
            raise ValueError("--season changes biome layers only; add --biomes")
        if world.geometry != "sphere":
            raise ValueError("a flat world has no latitude and no seasons; drop --season")
    if biomes and world.hydrology.model == "none":
        raise ValueError(
            "biome layers are unavailable for a world without hydrology; "
            "drop --biomes, or create a project with --hydrology hierarchical"
        )


def _difference(before: NDArray, centre: NDArray, after: NDArray, step: int) -> NDArray:
    """Rise per metre from samples `step` metres to each side of `centre`.

    NaN marks a neighbour beyond a world edge and makes the difference one-sided.
    """
    low, high = np.isnan(before), np.isnan(after)
    rise = np.where(high, centre, after) - np.where(low, centre, before)
    return rise / (step * np.maximum(2 - low.astype(int) - high, 1))


def _gradient(height_m: NDArray[np.float64], step: int = 1) -> tuple[NDArray, NDArray]:
    """Rise per metre to the east and south inside a one-metre grid with `step` rings around."""
    centre = height_m[step:-step, step:-step]
    rows, columns = height_m[step:-step], height_m[:, step:-step]
    east = _difference(rows[:, : -2 * step], centre, rows[:, 2 * step :], step)
    south = _difference(columns[: -2 * step], centre, columns[2 * step :], step)
    return east, south


def slope_degrees(height_m: NDArray[np.float64], step: int = 1) -> NDArray[np.float64]:
    """Slope of the samples inside the rings, see `_gradient`."""
    return np.degrees(np.arctan(np.hypot(*_gradient(height_m, step))))


def encode_slope(degrees: NDArray[np.float64]) -> NDArray[np.uint8]:
    """0 to 90 degrees as 0 to 255."""
    return np.rint(degrees / 90 * 255).astype(np.uint8)


def _within_world(world: WorldDefinition, region: Region, height: NDArray) -> NDArray:
    """A ringed height grid, with NaN where its rings lie beyond a world edge."""
    if world.geometry == "flat":
        # Beyond a world edge there is no sample; a wrap join is not an edge.
        rings = (height.shape[0] - region.height) // 2
        y = region.y_m + np.arange(-rings, region.height + rings)
        height[(y < 0) | (y + 1 > world.height_m)] = np.nan
        if world.boundary == "bounded":
            x = region.x_m + np.arange(-rings, region.width + rings)
            height[:, (x < 0) | (x + 1 > world.width_m)] = np.nan
    return height


def _noise(
    world: WorldDefinition,
    points: NDArray[np.float64],
    octaves: tuple,
    stream: str,
    start: float = 0.0,
) -> NDArray[np.float64]:
    """`start` plus weighted gradient noise of `octaves` (spacing, weight) at carrier points.

    3D noise: on the sphere's surface, on a cylinder as long around as a wrapped world, or on a
    plane, each octave turned out of the map's axes.
    """
    if len(points) > _NOISE_BATCH:  # same values, but the corner arrays stay in the cache
        parts = range(0, len(points), _NOISE_BATCH)
        return np.concatenate(
            [_noise(world, points[i : i + _NOISE_BATCH], octaves, stream, start) for i in parts]
        )
    if world.geometry == "sphere":
        where = points.T * world.radius_m
    else:
        x, y = points[:, 0], points[:, 1]
        if world.boundary == "wrap_x":
            around = world.width_m / (2 * math.pi)
            where = np.stack((around * np.cos(x / around), around * np.sin(x / around), y))
        else:
            where = np.stack((x, y, np.zeros_like(x)))
    return _octaves(world, stream, where, octaves, np.full(len(points), start))


def _octaves(world, stream, where, octaves, total):
    """Add gradient noise of each (spacing, weight) octave at `where` (3 x N) to `total`."""
    salts = step_rng(world.seed, stream).integers(0, 2**64, len(octaves), np.uint64)
    turn = np.eye(3)
    for (spacing, weight), salt in zip(octaves, salts, strict=True):
        turn = _TURN @ turn
        at = tuple((row[0] * where[0] + row[1] * where[1] + row[2] * where[2]) for row in turn)
        total += weight * gradient_noise(tuple(a / spacing for a in at), salt)
    return total


def climate(base: WorldBackbone, points: NDArray[np.float64]) -> NDArray[np.float64]:
    """Climate moisture in [0, 1] at carrier points (N x 2 metres, or N x 3 unit directions)."""
    world = base.world
    if world.geometry == "sphere":
        long_m = world.radius_m * math.pi / 2  # a cube-face edge
    else:
        long_m = max(world.width_m, world.height_m)
    octaves = [(long_m / cells, weight) for cells, weight in CLIMATE_CELLS]
    octaves += CLIMATE_LENGTHS_M
    return np.clip(_noise(world, points, octaves, CLIMATE_STREAM, 0.5), 0, 1)


class _Areas:
    """Convex carrier polygons, as fans of triangles: which points lie inside one of them."""

    def __init__(self, world: WorldDefinition, footprints: list) -> None:
        self._radius = world.radius_m if world.geometry == "sphere" else None
        self._period = world.width_m if world.boundary == "wrap_x" else None
        dimensions = 3 if self._radius else 2
        rings = _rings([part for shape in footprints for part in shape.convex], world)
        fans = [r[:, (0, k, k + 1)] for r in rings for k in range(1, r.shape[1] - 1)]
        triangles = np.concatenate(fans) if fans else np.empty((0, 3, dimensions))
        triangles = _copies(triangles, self._period)
        following = np.roll(triangles, -1, axis=1)
        centre = triangles.mean(axis=1, keepdims=True)
        if self._radius:
            normals = _unit(np.cross(triangles, following))
            offsets = np.zeros(triangles.shape[:2])
            self._centres = centre[:, 0]
        else:
            step = following - triangles
            normals = _unit(np.stack((-step[..., 1], step[..., 0]), axis=-1))
            offsets = _dot(normals, triangles)
        sign = np.where((_dot(normals, centre) - offsets).sum(axis=1) < 0, -1.0, 1.0)
        self._normals, self._offsets = normals * sign[:, None, None], offsets * sign[:, None]
        self._index = _box(self._radius, triangles, np.full(len(triangles), _TOLERANCE_M))

    def contain(self, points: NDArray[np.float64]) -> NDArray[np.bool_]:
        if self._period:
            points = np.stack((points[:, 0] % self._period, points[:, 1]), axis=1)
        result = np.zeros(len(points), dtype=bool)
        scale = self._radius or 1.0
        for sample, item in self._index.pairs(points * scale):
            p = points[sample]
            side = _dot(self._normals[item], p[:, None]) - self._offsets[item]
            inside = (side * scale >= -_TOLERANCE_M).all(axis=1)
            if self._radius:
                inside &= _dot(p, self._centres[item]) > 0
            result[sample[inside]] = True
        return result


def _rings(polygons: list, world: WorldDefinition) -> list[NDArray]:
    """One array per vertex count: an ocean has a hundred thousand polygons."""
    sizes = {}
    for polygon in polygons:
        sizes.setdefault(len(polygon), []).append(polygon)
    rings = [np.asarray(sizes[size], dtype=float) for size in sorted(sizes)]
    if world.geometry == "sphere":
        return rings
    return [_near(r, world.width_m if world.boundary == "wrap_x" else None) for r in rings]


def _near(lines: NDArray, period: float | None) -> NDArray:
    """Flat (..., n, 2) lines made continuous across the wrap join, each starting in the world."""
    lines = lines[..., :2].copy()
    if period:
        x = np.unwrap(lines[..., 0], period=period)
        lines[..., 0] = x - np.floor(x[..., :1] / period) * period
    return lines


def _outlines(rings: NDArray, radius: float | None) -> tuple[NDArray, NDArray]:
    """Edges of N rings, all turned one way so that shared edges oppose, and which of
    them belong to a ring that is not collapsed to a line or point."""
    a, b = rings, np.roll(rings, -1, axis=1)
    if radius:
        area = (np.cross(a, b) * rings.mean(axis=1, keepdims=True)).sum(axis=(1, 2)) * radius**2
    else:
        a0, b0 = a - rings[:, :1], b - rings[:, :1]
        area = (a0[..., 0] * b0[..., 1] - a0[..., 1] * b0[..., 0]).sum(axis=1)
    edges = np.stack((a, b), axis=2)
    edges[area < -1e-3] = edges[area < -1e-3][:, :, ::-1]
    solid = np.repeat(np.abs(area) > 1e-3, rings.shape[1])
    return edges.reshape(-1, 2, rings.shape[2]), solid


def _copies(corners: NDArray, period: float | None) -> NDArray:
    """Geometry of a wrapped world, repeated one period either side."""
    if not period:
        return corners
    return np.concatenate([corners + (shift, 0.0) for shift in (-period, 0.0, period)])


def _box(radius: float | None, corners: NDArray, pad: NDArray) -> _Index:
    scale = radius or 1.0
    if radius and len(corners):  # a great-circle arc bulges beyond its chord
        chord = np.linalg.norm(corners - np.roll(corners, -1, axis=1), axis=-1).max(axis=1)
        pad = pad + radius * (1 - np.sqrt(np.maximum(1 - (chord / 2) ** 2, 0)))
    low = corners.min(axis=1) * scale - pad[:, None]
    high = corners.max(axis=1) * scale + pad[:, None]
    return _Index(low, high, 2 * WATER_REACH_M)


def _above_sea(segments: NDArray, sea: _Areas, sphere: bool) -> tuple[NDArray, NDArray]:
    """Which course segments are not wholly under the sea, and those cut at its shore.

    A course runs on beneath the sea to the node it drains to; that part is no fresh water.
    """
    wet = sea.contain(segments.reshape(-1, segments.shape[-1])).reshape(-1, 2)
    keep = ~wet.all(axis=1)
    segments, wet = segments[keep].copy(), wet[keep]
    row = np.flatnonzero(wet.any(axis=1))
    end = wet[row, 1].astype(int)  # which end is under the sea
    dry, under = segments[row, 1 - end], segments[row, end]
    for _ in range(32):
        middle = _unit(dry + under) if sphere else (dry + under) / 2
        inside = sea.contain(middle)[:, None]
        dry, under = np.where(inside, dry, middle), np.where(inside, middle, under)
    segments[row, end] = under
    return keep, segments


class FreshWater:
    """River courses and lake polygons in carrier space, for distances up to WATER_REACH_M.

    `sea` cuts the courses off at the shore.
    """

    def __init__(
        self, world: WorldDefinition, features: list, footprints: list, sea: _Areas
    ) -> None:
        self._radius = world.radius_m if world.geometry == "sphere" else None
        self._period = world.width_m if world.boundary == "wrap_x" else None
        dimensions = 3 if self._radius else 2
        segments, half = [], []
        for feature in features:
            if feature.kind in ("river", "world-outlet") and feature.width_m > 0:
                line = np.asarray(feature.geometry, dtype=float)
                if self._radius:
                    line = _directions(line[:, 0], line[:, 1])
                else:
                    line = _near(line, self._period)
                for k in range(len(line) - 1):
                    segments.append(line[k : k + 2])
                    half.append(feature.width_m / 2)
        segments = np.asarray(segments, dtype=float).reshape(-1, 2, dimensions)
        keep, segments = _above_sea(segments, sea, self._radius is not None)
        half = np.asarray(half, dtype=float)[keep]

        lakes = [s for s in footprints if s.kind == "lake"]
        self._lakes = _Areas(world, lakes)
        rings = _rings([s.vertices for s in lakes], world)  # no edges between a lake's parts
        outlines = [_outlines(ring, self._radius) for ring in rings]
        none = np.empty((0, 2, dimensions)), np.empty(0, dtype=bool)
        edges, solid = (np.concatenate(part) for part in zip(none, *outlines, strict=True))
        # An edge between two polygons of one lake surface is never the nearest point from
        # outside, and facets share most of their edges.
        rows = edges.reshape(len(edges), 2 * dimensions)
        reverse = edges[:, ::-1].reshape(rows.shape)
        edges = edges[~(solid & _listed(rows, reverse[solid]))]
        segments = _copies(np.concatenate((segments, edges)), self._period)
        half = np.concatenate((half, np.zeros(len(edges))))
        self._segments = segments
        self._half = np.tile(half, len(segments) // max(len(half), 1))
        self._index = _box(self._radius, segments, WATER_REACH_M + self._half)

    def distance_m(self, points: NDArray[np.float64]) -> NDArray[np.float64]:
        """Carrier metres from N carrier points to lake or river water, at most WATER_REACH_M."""
        if self._period:
            points = np.stack((points[:, 0] % self._period, points[:, 1]), axis=1)
        result = np.full(len(points), WATER_REACH_M)
        scale = self._radius or 1.0
        for start in range(0, len(points), _BATCH):
            part, out = points[start : start + _BATCH], result[start : start + _BATCH]
            out[self._lakes.contain(part)] = 0
            dry = np.flatnonzero(out > 0)
            for sample, item in self._index.pairs(part[dry] * scale):
                a, b = self._segments[item, 0], self._segments[item, 1]
                gap = _closest(part[dry[sample]], a, b, self._radius)[0] - self._half[item]
                np.minimum.at(out, dry[sample], np.maximum(gap, 0))
        return result


def water_proximity(distance_m: NDArray[np.float64]) -> NDArray[np.float64]:
    """1 at the water, 0 from WATER_REACH_M on."""
    return np.maximum(1 - distance_m / WATER_REACH_M, 0) ** 2


def fresh_water(
    world: WorldDefinition, cells: tuple[CellState, ...], water: RefinedWater | None
) -> tuple[FreshWater, FreshWater | None]:
    """Backbone water, which the overview knows too, and the finer water of a regional query."""
    sea, backbone = backbone_water(world, cells)
    return backbone, None if water is None else finer_water(world, cells, water, sea)


def backbone_water(
    world: WorldDefinition, cells: tuple[CellState, ...]
) -> tuple[_Areas, FreshWater]:
    """The sea, which is inherited from the backbone alone, and the backbone's fresh water."""
    sea = _Areas(world, [s for c in cells for s in c.footprints if s.kind == "sea"])
    features = {f.feature_id: f for c in cells for f in c.inherited}
    shapes = {(s.feature_id, s.parent_id, s.vertices): s for c in cells for s in c.footprints}
    return sea, FreshWater(world, list(features.values()), list(shapes.values()), sea)


def finer_water(
    world: WorldDefinition, cells: tuple[CellState, ...], water: RefinedWater, sea: _Areas
) -> FreshWater:
    """The fresh water of a query that the backbone does not hold."""
    features = {f.feature_id for c in cells for f in c.inherited}
    shapes = {(s.feature_id, s.parent_id, s.vertices) for c in cells for s in c.footprints}
    return FreshWater(
        world,
        [f for f in water.features if f.feature_id not in features],
        [s for s in water.footprints if (s.feature_id, s.parent_id, s.vertices) not in shapes],
        sea,
    )


def proximity_at(
    base: WorldBackbone,
    sources: tuple[FreshWater, FreshWater | None],
    first: NDArray[np.float64],
    second: NDArray[np.float64],
    points: NDArray[np.float64],
) -> NDArray[np.float64]:
    """Nearness to fresh water in [0, 1] at N positions; `points` are their carrier points.

    Finer water fades out within a metre of an overview anchor, so it agrees with the overview.
    """
    backbone, finer = sources
    near = water_proximity(backbone.distance_m(points))
    if finer is not None:
        fine = water_proximity(finer.distance_m(points))
        more = np.flatnonzero(fine > near)
        gap = anchor_distance_m(base.world, first[more], second[more])
        taper = np.where(gap < _ANCHOR_M, 0.0, np.minimum(gap, 1))
        near[more] = np.maximum(near[more], fine[more] * taper)
    return near


def dryness_cells(base: WorldBackbone) -> NDArray[np.float64]:
    """Dryness in [0, 1] of every backbone cell, from its sea cells and cell heights."""
    world, mesh, drainage = base.world, base.mesh, base.drainage
    cells = len(mesh.cell_ids)
    around = [set() for _ in range(cells)]  # cells that share a corner
    for vertex in np.flatnonzero(mesh.vertex_is_corner):
        for cell in mesh.vertex_sources[vertex]:
            around[cell].update(mesh.vertex_sources[vertex])
    places = mesh.positions
    height = np.maximum(drainage.ground_m, world.sea_level_m) / world.height_range_m
    cost = np.where(drainage.sea, 0.0, np.inf)
    heap = [(0.0, int(cell)) for cell in np.flatnonzero(drainage.sea)]
    while heap:
        spent, cell = heapq.heappop(heap)
        if spent > cost[cell]:
            continue
        for other in sorted(around[cell]):
            if world.geometry == "sphere":
                cosine = float(places[cell] @ places[other])
                length = world.radius_m * math.acos(min(1.0, max(-1.0, cosine)))
            else:
                east, south = places[other, :2] - places[cell, :2]
                if world.boundary == "wrap_x":
                    east -= round(east / world.width_m) * world.width_m
                length = math.hypot(east, south)
            total = spent + length + DRY_CLIMB_M * max(0.0, height[other] - height[cell])
            if total < cost[other]:
                cost[other] = total
                heapq.heappush(heap, (total, other))
    if world.geometry == "sphere":
        longest = 2 * math.pi * world.radius_m
    else:
        longest = max(world.width_m, world.height_m)
    dry = np.minimum(cost / DRY_FULL_M, 1) * min(longest / DRY_WORLD_M, 1)
    dry[np.isinf(cost)] = 0  # no sea, nothing to be cut off from
    return dry


@lru_cache(maxsize=1)
def _dryness(world: WorldDefinition) -> tuple[NDArray[np.float64], float]:
    """Dryness at the four corners of every backbone cell, and its mean over the land."""
    base = water_model(world)[0]
    mesh, dry = base.mesh, dryness_cells(base)
    cells = len(mesh.cell_ids)
    areas = np.where(base.drainage.sea, 0, mesh.areas_m2)
    mean = float(dry @ areas / areas.sum()) if areas.any() else 0.0
    # Every cell has eight triangles around its centre; every other one starts at a corner.
    corners = mesh.triangles[:, 1].reshape(cells, 8)[:, ::2]
    shared = np.zeros(len(mesh.vertex_ids))
    for vertex in np.flatnonzero(mesh.vertex_is_corner):
        sources = list(mesh.vertex_sources[vertex])
        shared[vertex] = dry[sources].mean()
    return shared[corners], mean


def dryness_at(base: WorldBackbone, points: NDArray[np.float64]) -> NDArray[np.float64]:
    """Dryness in [0, 1] at carrier points, bilinear inside the backbone cell."""
    corners = _dryness(base.world)[0]
    if base.world.boundary == "wrap_x":
        points = np.stack((points[:, 0] % base.world.width_m, points[:, 1]), axis=1)
    _, cell, local = base.displacement._cells(points)
    east, south = ((np.clip(local, -1, 1) + 1) / 2).T
    q = corners[cell]  # north-west, north-east, south-east, south-west
    north = q[:, 0] + (q[:, 1] - q[:, 0]) * east
    return north + (q[:, 3] + (q[:, 2] - q[:, 3]) * east - north) * south


def _drying(base: WorldBackbone, points: NDArray[np.float64]) -> NDArray[np.float64]:
    """What dryness takes off the moisture. The climate is raised by what it takes off the
    average land, so a world keeps its forests and they move towards its coasts."""
    return DRYNESS_WEIGHT * (dryness_at(base, points) - _dryness(base.world)[1])


def moisture_at(
    base: WorldBackbone,
    sources: tuple[FreshWater, FreshWater | None],
    first: NDArray[np.float64],
    second: NDArray[np.float64],
    points: NDArray[np.float64],
) -> NDArray[np.float64]:
    """Moisture in [0, 1] at N positions, see `proximity_at`."""
    near = proximity_at(base, sources, first, second, points)
    noise = shore_noise(base, points, near)
    band = bands_at(base, second, points)[0]
    return _moisture(climate(base, points), near, noise, _drying(base, points), band)


def shore_noise(
    base: WorldBackbone, points: NDArray[np.float64], near: NDArray[np.float64]
) -> NDArray[np.float64]:
    """Noise of WETLAND_OCTAVES where fresh water is within reach, 0 elsewhere."""
    noise = np.zeros(len(points))
    at = np.flatnonzero(near)
    noise[at] = _noise(base.world, points[at], WETLAND_OCTAVES, WETLAND_STREAM)
    return noise


def _moisture(
    dampness: NDArray, near: NDArray, noise: NDArray, drying: NDArray, band: NDArray | float = 0.0
) -> NDArray[np.float64]:
    # Noise below 0 weakens the water's share and pulls it in; above 0 lets it reach further.
    # In the water itself (near is 1) it stays whole, or lakes would look blotchy.
    wet = np.where(near < 1, np.clip(1 + noise, 0, 1) * near**0.5**noise, 1.0)
    return np.clip(dampness + WATER_WEIGHT * wet - drying + band, 0, 1)


def wetland_shore(
    near: NDArray[np.float64], dampness: NDArray[np.float64], noise: NDArray[np.float64]
) -> NDArray[np.bool_]:
    """Which positions lie within the wetland width of fresh water, see WETLAND_WIDTH_M.

    `near`, `dampness` and `noise` are their nearness to water, their climate and `shore_noise`.
    """
    width = WETLAND_WIDTH_M + WETLAND_GAIN_M * (dampness - WET_MOISTURE)
    width = np.clip(width, 0, WETLAND_MOST_M)
    return near > water_proximity(width * (1 + noise))


def _edge_noise(
    world: WorldDefinition,
    stream: str,
    bound_deg: float,
    points: NDArray[np.float64],
    finest: int | None = None,
) -> NDArray[np.float64]:
    """Degrees within `bound_deg` that move a latitude edge at N carrier points of a sphere.

    `finest` limits the number of octaves, coarsest first.
    """
    if len(points) > _NOISE_BATCH:  # same values, but the corner arrays stay in the cache
        parts = range(0, len(points), _NOISE_BATCH)
        return np.concatenate(
            [
                _edge_noise(world, stream, bound_deg, points[i : i + _NOISE_BATCH], finest)
                for i in parts
            ]
        )
    heights = []
    height = bound_deg * 3 / 4  # the whole series of quarters adds up to the bound
    while math.radians(height) * _EDGE_SPACING * world.radius_m >= _EDGE_FINEST_M:
        heights.append(height)
        height /= 4
    octaves = [(math.radians(h) * _EDGE_SPACING, h) for h in heights[:finest]]
    return _octaves(world, stream, points.T, octaves, np.zeros(len(points)))


def _past_edge(past: NDArray[np.float64], bound_deg: float, edge_at) -> NDArray[np.bool_]:
    """`past >= edge_at(indices)`, for degrees `past` a line that noise within `bound_deg` moves.

    The noise is read only where it decides.
    """
    result = past >= bound_deg
    edge = np.flatnonzero((past >= -bound_deg) & ~result)
    for start in range(0, edge.size, _NOISE_BATCH):
        part = edge[start : start + _NOISE_BATCH]
        result[part] = past[part] >= edge_at(part)
    return result


def snow_at(
    base: WorldBackbone,
    longitude: NDArray[np.float64],
    latitude: NDArray[np.float64],
    points: NDArray[np.float64],
    north_line: float = SNOW_LINE_DEG,
    south_line: float = SNOW_LINE_DEG,
) -> NDArray[np.bool_]:
    """Which positions lie under polar snow; `points` are their carrier points.

    Snow starts where the absolute latitude reaches the line of its hemisphere plus an offset
    fixed to the world, so moving a line, as a season does, keeps the shape of the edge.
    """
    world = base.world
    if world.geometry != "sphere":
        return np.zeros(len(points), dtype=bool)

    def edge_at(part: NDArray) -> NDArray:
        moved = np.where(latitude[part] < 0, SNOW_LINE_DEG - south_line, north_line - SNOW_LINE_DEG)
        where = points[part]
        if moved.any():  # read the noise where the edge lies in spring
            where = base.displacement.carrier(longitude[part], latitude[part] - moved)
        return _edge_noise(world, SNOW_STREAM, SNOW_OFFSET_DEG, where)

    beyond = np.abs(latitude) - np.where(latitude >= 0, north_line, south_line)
    return _past_edge(beyond, SNOW_OFFSET_DEG, edge_at)


def bands_at(
    base: WorldBackbone, latitude: NDArray[np.float64], points: NDArray[np.float64]
) -> tuple[NDArray[np.float64], NDArray[np.bool_], NDArray[np.bool_], NDArray[np.bool_]]:
    """What latitude does at N positions: the moisture it adds, which are cold enough for tundra
    (t reaches TUNDRA_DEG), which warm enough for desert (t below DESERT_DEG) and which for
    savanna (t below SAVANNA_DEG).

    Nothing, and none of them, off a sphere.
    """
    world = base.world
    if world.geometry != "sphere":
        none = np.zeros(len(points), dtype=bool)
        return np.zeros(len(points)), none, none, none

    def offset(where: NDArray, finest: int | None = None) -> NDArray:
        return _edge_noise(world, BAND_STREAM, BAND_OFFSET_DEG, where, finest)

    coarse = offset(points, _BAND_OCTAVES)
    t = np.abs(latitude) + coarse

    def reaches(line: float) -> NDArray[np.bool_]:  # only near a line do the finer octaves decide
        return _past_edge(
            t - line, _BAND_FINE_DEG, lambda part: coarse[part] - offset(points[part])
        )

    lines = reaches(TUNDRA_DEG), ~reaches(DESERT_DEG), ~reaches(SAVANNA_DEG)
    return np.interp(t, *BAND_MOISTURE), *lines


def classify(
    water: NDArray[np.uint8],
    natural_deg: NDArray[np.float64],
    snow: NDArray[np.bool_],
    shore: NDArray[np.bool_],
    moisture: NDArray[np.float64],
    tundra: NDArray[np.bool_],
    warm: NDArray[np.bool_],
    hot: NDArray[np.bool_],
) -> NDArray[np.uint8]:
    """Biome IDs from the water category, natural slope, snow, `wetland_shore`, moisture and the
    positions of `bands_at` for tundra, desert and savanna."""
    wet = moisture >= WET_MOISTURE
    wetland = wet & shore & (natural_deg <= WETLAND_SLOPE_DEG)
    desert = warm & (moisture < DESERT_MOISTURE)
    steppe = moisture < STEPPE_MOISTURE
    rock = natural_deg >= ROCK_SLOPE_DEG
    return np.select(
        (water != 0, rock, snow, wetland, tundra, wet, desert, hot, steppe),
        (WATER, ROCK, SNOW, WETLAND, TUNDRA, FOREST, DESERT, SAVANNA, STEPPE),
        GRASSLAND,
    ).astype(np.uint8)


def biome_preview(biome: NDArray[np.uint8], height_m: NDArray[np.float64]) -> NDArray[np.uint8]:
    """Biome colours under a light north-west hillshade; `height_m` carries one ring.

    Water stays flat. The shading is fixed in metres, so neighbouring regions match.
    """
    colours = np.asarray(COLOURS, dtype=float)
    image = np.empty((*biome.shape, 3), dtype=np.uint8)
    for start in range(0, biome.shape[0], ROW_BATCH):  # floats of a whole region weigh 100 MB
        ids = biome[start : start + ROW_BATCH]
        gradient = _gradient(height_m[start : start + len(ids) + 2])
        east, south = (_SHADE_EXAGGERATION * rise for rise in gradient)
        light = (east + south + 1) / np.sqrt(3 * (east**2 + south**2 + 1))  # level: 1 / sqrt(3)
        shade = np.clip(1 + 0.5 * (light - 1 / math.sqrt(3)), 0.8, 1.1)
        shade = np.where(ids == WATER, 1.0, shade)
        shaded = np.rint(colours[ids] * shade[..., None])
        image[start : start + len(ids)] = np.clip(shaded, 0, 255)
    return image


def region_layers(
    world: WorldDefinition,
    region: Region,
    ringed: NDArray[np.uint16],
    category: NDArray[np.uint8],
    water: RefinedWater,
    kept: dict,
    season: str = "spring",
) -> dict[str, NDArray[np.uint8]]:
    """Every biome layer of a region, from what its terrain and water were made of.

    `ringed`, `category`, `water` and `kept` are those of
    `generate_region_water(margin=ROCK_STEP_M)`.
    """
    base, cells = water_model(world)
    sources = fresh_water(world, cells, water)
    spare = ROCK_STEP_M - 1
    ringed = ringed[spare : ringed.shape[0] - spare, spare : ringed.shape[1] - spare]
    height_m = _within_world(world, region, ringed * (world.height_range_m / 65535))
    natural_m = _within_world(world, region, kept["natural"] * world.height_range_m)
    natural = slope_degrees(natural_m, ROCK_STEP_M)
    x = region.x_m + np.arange(region.width, dtype=float) + 0.5
    moisture = np.empty((region.height, region.width), dtype=np.uint8)
    biome = np.empty_like(moisture)
    for start in range(0, region.height, ROW_BATCH):
        y = region.y_m + np.arange(start, min(start + ROW_BATCH, region.height), dtype=float) + 0.5
        first, second = np.broadcast_arrays(*_positions(world, region, x[None, :], y[:, None]))
        rows = slice(start, start + len(y))
        points = kept["carrier"][rows].reshape(-1, kept["carrier"].shape[-1])
        near = proximity_at(base, sources, first.ravel(), second.ravel(), points)
        dampness = climate(base, points)
        noise = shore_noise(base, points, near)
        band, *lines = bands_at(base, second.ravel(), points)
        value = _moisture(dampness, near, noise, _drying(base, points), band)
        snow = snow_at(base, first.ravel(), second.ravel(), points, *snow_lines(season))
        shore = wetland_shore(near, dampness, noise)
        ids = classify(category[rows].ravel(), natural[rows].ravel(), snow, shore, value, *lines)
        moisture[rows] = np.rint(value * 255).reshape(len(y), region.width)
        biome[rows] = ids.reshape(len(y), region.width)
    return {
        SLOPE_LAYER: encode_slope(slope_degrees(height_m)),
        MOISTURE_LAYER: moisture,
        BIOME_LAYER: biome,
        PREVIEW_LAYER: biome_preview(biome, height_m),
    }


def _natural_slope_around(
    world: WorldDefinition, first: NDArray[np.float64], second: NDArray[np.float64]
) -> NDArray[np.float64]:
    """Natural slope at single positions, from the samples a region grid would hold around them.

    On a sphere the neighbours lie east and north, as in a region anchored at the position, also
    past a pole.
    """
    step = ROCK_STEP_M
    x = np.stack((first, first - step, first + step, first, first))
    y = np.stack((second, second, second, second - step, second + step))
    outside = np.zeros(x.shape, dtype=bool)
    if world.geometry == "sphere":
        lon, lat = np.radians(first), np.radians(second)
        cos, sin = np.cos(lat), np.sin(lat)
        up = np.stack((cos * np.cos(lon), cos * np.sin(lon), sin))
        east = np.stack((-np.sin(lon), np.cos(lon), np.zeros_like(lon)))
        north = np.stack((-sin * np.cos(lon), -sin * np.sin(lon), cos))
        angle = step / world.radius_m
        a, b, c = np.stack(  # each: west, east, north and south of every position
            [math.cos(angle) * up + math.sin(angle) * to for to in (-east, east, north, -north)], 1
        )
        x = np.stack((first, *np.degrees(np.arctan2(b, a))))
        y = np.stack((second, *np.degrees(np.arctan2(c, np.hypot(a, b)))))
    else:
        outside = (y < 0) | (y >= world.height_m)
        if world.boundary == "wrap_x":
            x = x % world.width_m
        else:
            outside |= (x < 0) | (x >= world.width_m)
        x, y = np.where(outside, first, x), np.where(outside, second, y)
    moved = water_model(world)[0].displacement
    carrier, detail = moved.carrier_and_detail(x.ravel(), y.ravel())
    height = _terrain_field(world, x, y, moved.positions(carrier), moved.positions(detail))
    height = np.where(outside, np.nan, height * world.height_range_m)
    centre, west, east, north, south = height
    return np.degrees(
        np.arctan(
            np.hypot(_difference(west, centre, east, step), _difference(north, centre, south, step))
        )
    )


def _ringed(array: NDArray, wraps: bool) -> NDArray:
    """One ring around a whole-world raster; east meets west on a sphere and a wrapped world."""
    rows = np.pad(array, ((1, 1), (0, 0)), "edge")
    return np.pad(rows, ((0, 0), (1, 1)), "wrap" if wraps else "edge")


def _calm(ids: NDArray[np.uint8], wraps: bool) -> NDArray[np.uint8]:
    """Preview colours for samples too far apart to draw the edges between them: no lone pixels.

    Open land, forest, wetland, desert and tundra take the 3 x 3 majority among grass, the wooded
    two (a wetland being narrower than such a pixel) and each other kind. A lone water sample
    reads as the land around it.
    """

    def around(mask: NDArray[np.bool_]) -> NDArray[np.uint8]:
        ring = _ringed(mask.astype(np.uint8), wraps)
        rows, columns = ids.shape
        return sum(ring[r : r + rows, c : c + columns] for r in range(3) for c in range(3))

    lone = (ids == WATER) & (around(ids == WATER) == 1)
    wooded = (ids == FOREST) | (ids == WETLAND)
    grass = ids == GRASSLAND
    others = (DESERT, TUNDRA, SAVANNA, STEPPE)
    changed = wooded | grass | np.isin(ids, others) | lone
    forests, grasses = around(wooded), around(grass)
    majority = np.where(forests > grasses, FOREST, GRASSLAND)  # a tie goes to the kind listed first
    most = np.maximum(forests, grasses)
    for code in others:
        count = around(ids == code)
        majority[count > most] = code
        most = np.maximum(most, count)
    shown = ids.copy()
    shown[changed] = majority[changed]
    shown[lone & (around(ids == SNOW) > 4)] = SNOW
    return shown


def overview_layers(
    world: WorldDefinition,
    pixels: NDArray[np.uint16],
    kept: dict,
    symbols: NDArray[np.bool_],
    season: str = "spring",
) -> dict[str, NDArray[np.uint8]]:
    """Every biome layer of the whole-world overview: the region rules at its sample centres.

    `pixels` and `kept` are those of `generate_overview`. Only backbone water exists here.
    The preview alone is calmed (see `_calm`) and draws water too small for a sample where
    `symbols` marks it.
    """
    base, cells = water_model(world)
    sources = fresh_water(world, cells, None)
    category = kept["category"]
    moisture = np.empty_like(category)
    biome = np.empty_like(category)
    for start in range(0, category.shape[0], ROW_BATCH):
        first, second = sample_positions(world, start, start + ROW_BATCH)
        rows = slice(start, start + len(first))
        first, second = first.ravel(), second.ravel()
        points = kept["carrier"][rows].reshape(-1, kept["carrier"].shape[-1])
        dry = category[rows].ravel() == 0
        natural = np.zeros(len(points))  # water wins over rock
        natural[dry] = _natural_slope_around(world, first[dry], second[dry])
        near = proximity_at(base, sources, first, second, points)
        dampness = climate(base, points)
        noise = shore_noise(base, points, near)
        band, *lines = bands_at(base, second, points)
        value = _moisture(dampness, near, noise, _drying(base, points), band)
        snow = snow_at(base, first, second, points, *snow_lines(season))
        shore = wetland_shore(near, dampness, noise)
        ids = classify(category[rows].ravel(), natural, snow, shore, value, *lines)
        moisture[rows] = np.rint(value * 255).reshape(category[rows].shape)
        biome[rows] = ids.reshape(category[rows].shape)
    sphere = world.geometry == "sphere"
    wraps = sphere or world.boundary == "wrap_x"
    across = 2 * math.pi * world.radius_m if sphere else world.width_m
    coarse = across / biome.shape[1] > WATER_REACH_M
    shown = np.where(symbols, WATER, _calm(biome, wraps) if coarse else biome).astype(np.uint8)
    # Relief in pixel units, so the shading reads the same on a small world and on a planet.
    relief = _ringed(pixels * (_OVERVIEW_RELIEF / 65535), wraps)
    return {
        MOISTURE_LAYER: moisture,
        BIOME_LAYER: biome,
        PREVIEW_LAYER: biome_preview(shown, relief),
    }


def region_biome_metadata(metadata: dict, season: str = "spring") -> dict:
    """Add the biome layers to the metadata of a region export."""
    return _biome_metadata(metadata, season) | {
        "slope": {
            "layer": SLOPE_LAYER,
            "encoding": "uint8; degrees = value / 255 * 90",
            "method": (
                "central differences of the heightmap samples one metre apart, with one sample "
                "beyond the region; one-sided only at real world edges"
            ),
        }
    }


def overview_biome_metadata(metadata: dict, season: str = "spring") -> dict:
    """Add the biome layers to the metadata of an overview export."""
    result = _biome_metadata(metadata, season)
    result["biome"] |= {
        "rule": "the region rules at each sample centre, with backbone water only",
        "preview_water_symbols": "major overview water, drawn on the preview only",
        "preview_smoothing": (
            f"where samples are more than {WATER_REACH_M} m apart, the preview shows the 3 x 3 "
            "majority among grass, forest with wetland, desert, tundra, savanna and steppe, and "
            "hides lone water samples"
        ),
    }
    return result


def _biome_metadata(metadata: dict, season: str) -> dict:
    omitted = [layer for layer in metadata["omitted_layers"] if layer != "biomes"]
    north, south = snow_lines(season)
    return metadata | {
        "season": season,
        "omitted_layers": omitted,
        "biome": {
            "layer": BIOME_LAYER,
            "preview": PREVIEW_LAYER,
            "encoding": "uint8 IDs, see legend; the preview is presentation only",
            "legend": {str(code): name for code, name in BIOMES.items()},
            "precedence": [
                "water",
                "rock",
                "snow",
                "wetland",
                "tundra",
                "forest",
                "desert",
                "savanna",
                "steppe",
                "grassland",
            ],
            "natural_slope": (
                "slope of relief and detail before erosion and water carving, not quantized, by "
                "central differences of samples rock_slope_step_metres to each side"
            ),
            "thresholds": {
                "rock_slope_degrees": ROCK_SLOPE_DEG,
                "rock_slope_step_metres": ROCK_STEP_M,
                "wetland_max_slope_degrees": WETLAND_SLOPE_DEG,
                "wetland_and_forest_min_moisture": WET_MOISTURE,
            },
            "wetland_width": {
                "rule": (
                    "distance to fresh water below clamp(width_m + gain_m * (climate - "
                    "wetland_and_forest_min_moisture), 0, most_m) * (1 + noise), at most "
                    "water_reach_m"
                ),
                "width_m": WETLAND_WIDTH_M,
                "gain_m": WETLAND_GAIN_M,
                "most_m": WETLAND_MOST_M,
                "stream": WETLAND_STREAM,
                "noise": "weighted, turned 3D gradient noise",
                "octaves_metres_and_weight": [list(o) for o in WETLAND_OCTAVES],
            },
            "snow": {
                "geometry": "spherical worlds only",
                "rule": "abs(latitude) >= line + offset",
                "north_line_degrees": north,
                "south_line_degrees": south,
                "stream": SNOW_STREAM,
                "offset_bound_degrees": SNOW_OFFSET_DEG,
                "offset": (
                    "3D gradient noise at carrier directions; octaves a quarter apart in height "
                    f"and spacing, spacing {_EDGE_SPACING} times the height as an arc, down to 7 m"
                ),
            },
            "tundra": {
                "geometry": "spherical worlds only",
                "rule": "abs(latitude) + offset >= min_degrees",
                "min_degrees": TUNDRA_DEG,
                "stream": BAND_STREAM,
                "offset_bound_degrees": BAND_OFFSET_DEG,
                "offset": "gradient noise built like biome.snow.offset",
            },
            "desert": {
                "geometry": "spherical worlds only",
                "rule": "moisture < max_moisture and abs(latitude) + offset < max_degrees",
                "max_moisture": DESERT_MOISTURE,
                "max_degrees": DESERT_DEG,
                "offset": "the offset of biome.tundra",
            },
            "savanna": {
                "geometry": "spherical worlds only",
                "rule": "abs(latitude) + offset < max_degrees",
                "max_degrees": SAVANNA_DEG,
                "offset": "the offset of biome.tundra",
            },
            "steppe": {"rule": "moisture < max_moisture", "max_moisture": STEPPE_MOISTURE},
        },
        "moisture": {
            "layer": MOISTURE_LAYER,
            "encoding": "uint8; moisture = value / 255",
            "method": (
                "climate + water_weight * w - dryness.weight * (dryness - its world mean over "
                "land) + the latitude value, clipped to [0, 1]; w = min(1, max(0, 1 + n)) * "
                "max(0, 1 - d / water_reach_m) ** (2 ** (1 - n)), and 1 in water; "
                "n is the noise of biome.wetland_width at the same point; "
                "d is the carrier distance to lake or river water; water finer than the backbone "
                "fades out within 1 m of an overview anchor; river courses are cut at the sea"
            ),
            "water_reach_m": WATER_REACH_M,
            "water_weight": WATER_WEIGHT,
            "latitude": {
                "geometry": "spherical worlds only; 0 elsewhere",
                "rule": (
                    "added_moisture at t degrees, linear between them and constant beyond; t = "
                    f"abs(latitude) + the {_BAND_OCTAVES} coarsest octaves of biome.tundra.offset"
                ),
                "degrees": list(BAND_MOISTURE[0]),
                "added_moisture": list(BAND_MOISTURE[1]),
            },
            "dryness": {
                "weight": DRYNESS_WEIGHT,
                "method": (
                    "cheapest way from the sea over the backbone cells and their eight neighbours; "
                    "it costs its length plus climb_m for climbing the whole height range; "
                    "min(1, cost / full_m) * min(1, world size / world_m), bilinear inside a cell"
                ),
                "climb_m": DRY_CLIMB_M,
                "full_m": DRY_FULL_M,
                "world_m": DRY_WORLD_M,
            },
            "climate": {
                "stream": CLIMATE_STREAM,
                "method": (
                    "0.5 + weighted, turned 3D gradient noise at carrier points, within [0, 1]; "
                    "its lattice is 1.5 times the listed spacings"
                ),
                "octaves_cells_of_long_axis_and_weight": [list(o) for o in CLIMATE_CELLS],
                "octaves_metres_and_weight": [list(o) for o in CLIMATE_LENGTHS_M],
            },
        },
    }
