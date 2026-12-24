"""Settlements of a saved world: towns on a fixed world lattice; no I/O.

A town depends on the world and on its own lattice tile alone, so every region that shows it gives
the same place. Nothing here reads a season.
"""

import math
from collections import Counter
from dataclasses import asdict, dataclass
from functools import lru_cache

import numpy as np
from numpy.typing import NDArray

from pixel_world.biomes import (
    DESERT,
    TUNDRA,
    WATER_REACH_M,
    WETLAND,
    FreshWater,
    _Areas,
    _drying,
    _moisture,
    _within_world,
    backbone_water,
    bands_at,
    classify,
    climate,
    finer_water,
    proximity_at,
    shore_noise,
    slope_degrees,
    snow_at,
    wetland_shore,
)
from pixel_world.conditioning import _directions, _unit, water_model
from pixel_world.displacement import _FRAMES
from pixel_world.overview import ROW_BATCH
from pixel_world.region_water import _segments, region_water_preview
from pixel_world.regional import Region, _positions, _terrain_field, carrier_windows
from pixel_world.seeds import step_rng
from pixel_world.water_refinement import CellState, query_water
from pixel_world.world import WorldDefinition
from pixel_world.world_water import FACE_ORDER, WorldBackbone

MASK_LAYER = "settlements.png"
RECORDS_LAYER = "settlements.json"
SETTLEMENT_PREVIEW_LAYER = "settlements-preview.png"
LEGEND = {"none": 0, "village": 1, "town": 2, "fortress": 3}

# Biomes no town (and later no village) stands on; fortresses may.
UNSETTLED_BIOMES = (DESERT, TUNDRA)

TILE_M = 8000.0
MAJOR_BLOCKS = {"flat": 16, "sphere": 4}  # at most, along the long axis or a cube-face edge
MAJORS_STREAM = "settlements.majors"
MAJOR_TILES = 48  # random tiles a block looks at, besides those on backbone rivers
MAJOR_RIVER_POINTS = (8, 16)  # joins, other points
MAJOR_COAST_M = 4000.0
MAJOR_TIE_BREAK = 0.5

TOWNS_STREAM = "settlements.towns"
TOWN_CHANCE = 0.5
TOWN_RADIUS_M = 200.0
TOWN_SLOPE_DEG = 8.0
TOWN_BUILDABLE = 0.7  # least share of the footprint disc
TOWN_BOX_M = 1024.0
GRID_M = 32.0
MIDDLE = (0.2, 0.8)  # box centres lie in this part of a tile
RANDOM_BOXES, RIVER_BOXES = 12, 8
LEVEL_M = 200.0  # a box centre is compared with the ground this far to each side
BOX_COAST_M = 512.0
WATER_CLEARANCE_M = 24.0
COAST_M = 256.0
JOIN_M = WATER_REACH_M  # further off, a join could be missing from the water query
WEIGHTS = {
    "water_nearness": 1.5,
    "flatness": 1.0,
    "coast": 0.7,
    "river_join": 0.7,
    "buildable": 1.0,
    "wetland": -0.5,
    "snow": -1.0,
}

_FOOTPRINT, _RING, _CENTRE = (214, 72, 48), (150, 16, 16), (255, 255, 255)  # of the preview


def check_region_settlements(world: WorldDefinition, settlements: bool) -> None:
    """Reject an unsupported request before any generation or write."""
    if settlements and world.hydrology.model == "none":
        raise ValueError(
            "settlements are unavailable for a world without hydrology; "
            "drop --settlements, or create a project with --hydrology hierarchical"
        )


@dataclass(frozen=True)
class Lattice:
    """Town tiles: equal rectangles, or squares of equal angles on the faces of a cube.

    Positions are undisplaced points, as of `Displacement.points`; u and v count tiles.
    """

    world: WorldDefinition
    columns: int
    rows: int

    @property
    def faces(self) -> tuple[str, ...]:
        return FACE_ORDER if self.world.geometry == "sphere" else ("flat",)

    @property
    def block(self) -> int:
        """Tiles along the side of the block that names one major tile."""
        return math.ceil(max(self.columns, self.rows) / MAJOR_BLOCKS[self.world.geometry])

    def locate(self, points: NDArray[np.float64]) -> tuple[NDArray, NDArray, NDArray]:
        """The face, u and v of points."""
        if self.world.geometry == "flat":
            face = np.zeros(len(points), dtype=np.int64)
            u = points[:, 0] / self.world.width_m * self.columns
            return face, u, points[:, 1] / self.world.height_m * self.rows
        axis = abs(points).argmax(axis=1)  # ties go to x before y before z
        face = 2 * axis + (points[np.arange(len(points)), axis] < 0)
        normal, right, down = (np.einsum("ij,ij->i", points, _FRAMES[face, k]) for k in range(3))
        u, v = (np.arctan2(side, normal) * 4 / math.pi for side in (right, down))
        return face, (u + 1) * self.columns / 2, (v + 1) * self.rows / 2

    def tiles(self, points: NDArray[np.float64]) -> NDArray[np.int64]:
        """The tile (face, column, row) of each point."""
        face, u, v = self.locate(points)
        column = np.clip(np.floor(u), 0, self.columns - 1)
        row = np.clip(np.floor(v), 0, self.rows - 1)
        return np.stack((face, column, row), axis=1).astype(np.int64)

    def points(self, face: int, u: NDArray, v: NDArray) -> NDArray[np.float64]:
        """The inverse of `locate` on one face."""
        u, v = np.asarray(u) / self.columns, np.asarray(v) / self.rows
        if self.world.geometry == "flat":
            return np.stack((u * self.world.width_m, v * self.world.height_m), axis=1)
        normal, right, down = _FRAMES[face]
        a, b = (np.tan((2 * side - 1) * math.pi / 4)[:, None] for side in (u, v))
        return _unit(normal + a * right + b * down)

    def margin_m(self, tile: tuple, points: NDArray[np.float64]) -> NDArray[np.float64]:
        """Metres from points to the nearest edge of a tile, negative outside it."""
        face, column, row = tile
        sides = []
        for axis, place, count in ((0, column, self.columns), (1, row, self.rows)):
            for edge, sign in ((place, 1), (place + 1, -1)):
                if self.world.geometry == "flat":
                    size = (self.world.width_m, self.world.height_m)[axis]
                    sides.append(sign * (points[:, axis] - edge / count * size))
                else:  # the plane of the edge's great circle
                    slant = math.tan((2 * edge / count - 1) * math.pi / 4)
                    plane = _unit(_FRAMES[face, 1 + axis] - slant * _FRAMES[face, 0])
                    sides.append(sign * self.world.radius_m * np.arcsin(points @ plane))
        return np.min(sides, axis=0)


def town_lattice(world: WorldDefinition) -> Lattice:
    """Tiles of about TILE_M, at least one along each axis."""
    if world.geometry == "sphere":
        edge = max(1, round(world.radius_m * math.pi / 2 / TILE_M))
        return Lattice(world, edge, edge)
    return Lattice(
        world, max(1, round(world.width_m / TILE_M)), max(1, round(world.height_m / TILE_M))
    )


@dataclass(frozen=True)
class Town:
    """A town: its tile, whether it is major, its real position and what the site is like."""

    tile_id: str
    major: bool
    point: NDArray[np.float64]  # as of `Displacement.points`
    first: float
    second: float
    coast: bool
    fresh_water_m: float

    @property
    def settlement_id(self) -> str:
        return f"town:{self.tile_id}"


@dataclass(frozen=True)
class _Geography:
    """What choosing sites reads of a world's backbone, built once per world."""

    lattice: Lattice
    base: WorldBackbone
    cells: tuple[CellState, ...]
    sea: _Areas
    fresh: FreshWater
    # Points on backbone rivers in the middle of a tile, joins first.
    river_points: NDArray[np.float64]
    river_joins: NDArray[np.bool_]
    river_tiles: NDArray[np.int64]


def _rivers(features) -> dict:
    return {f.feature_id: f for f in features if f.kind == "river" and f.width_m > 0}


def _model_points(world: WorldDefinition, geometry: list) -> NDArray[np.float64]:
    """Carrier points of saved water geometry."""
    line = np.asarray(geometry, dtype=float).reshape(-1, 2)
    return _directions(line[:, 0], line[:, 1]) if world.geometry == "sphere" else line


def _joins(rivers: dict) -> list[tuple[float, float]]:
    """Where rivers meet: one ends on the course of another, or two end where the next starts."""

    def key(place: tuple) -> tuple:  # levels of refinement name the same place differently
        return round(place[0], 6), round(place[1], 6)

    starts = {key(f.geometry[0]) for f in rivers.values()}
    into_rivers = [f for f in rivers.values() if any(to in rivers for to in f.downstream_ids)]
    ends = Counter(key(f.geometry[-1]) for f in into_rivers)
    return sorted(place for place, count in ends.items() if count > 1 or place not in starts)


@lru_cache(maxsize=1)
def _geography(world: WorldDefinition) -> _Geography:
    base, cells = water_model(world)
    sea, fresh = backbone_water(world, cells)
    lattice = town_lattice(world)
    rivers = _rivers(f for c in cells for f in c.inherited)
    joins = _model_points(world, _joins(rivers))
    middles = [np.empty((0, joins.shape[1]))]
    for _, river in sorted(rivers.items()):
        line = _model_points(world, river.geometry)
        # Half way along each segment, also across a wrap join or the antimeridian.
        step = base.displacement._wrapped(line[1:] - line[:-1])
        middles.append(base.displacement._step(line[:-1], step / 2))
    points = base.displacement.real(np.concatenate((joins, *middles)), 1.0)
    _, u, v = lattice.locate(points)
    low, high = MIDDLE
    keep = np.all([(low <= t % 1) & (t % 1 <= high) for t in (u, v)], axis=0)
    joined = np.arange(len(points)) < len(joins)
    return _Geography(
        lattice, base, cells, sea, fresh, points[keep], joined[keep], lattice.tiles(points[keep])
    )


def _shifted(
    world: WorldDefinition, points: NDArray[np.float64], right: NDArray, down: NDArray
) -> NDArray[np.float64]:
    """Points moved by metres along two level axes, on a sphere along great circles.

    Bounded worlds are not left by moving: `Displacement.positions` brings points back.
    """
    if world.geometry == "flat":
        moved = points + np.stack(np.broadcast_arrays(right, down), axis=-1)
        if world.boundary == "wrap_x":
            moved[:, 0] %= world.width_m
        return moved
    helper = np.where(abs(points[:, 2:]) < 0.9, (0.0, 0.0, 1.0), (1.0, 0.0, 0.0))
    east = _unit(np.cross(helper, points))
    south = np.cross(east, points)
    angle = np.hypot(right, down) / world.radius_m
    step = np.expand_dims(right, -1) * east + np.expand_dims(down, -1) * south
    factor = np.sinc(angle / math.pi) / world.radius_m
    return _unit(np.expand_dims(np.cos(angle), -1) * points + np.expand_dims(factor, -1) * step)


def _gap_m(base: WorldBackbone, points: NDArray, other: NDArray) -> NDArray[np.float64]:
    """Metres between points, the short way round."""
    chord = np.linalg.norm(base.displacement._wrapped(points - other), axis=-1)
    if base.world.geometry == "flat":
        return chord
    return 2 * base.world.radius_m * np.arcsin(np.minimum(chord / 2, 1))


def _ground(geo: _Geography, points: NDArray) -> tuple[NDArray, NDArray, NDArray]:
    """Natural height in metres, whether it is above the sea, and the carrier points."""
    world, moved = geo.base.world, geo.base.displacement
    first, second = moved.positions(points)
    carrier, detail = moved.carrier_and_detail(first, second)
    field = _terrain_field(world, first, second, moved.positions(carrier), moved.positions(detail))
    height = world.height_min_m + field * world.height_range_m
    return height, (height > world.sea_level_m) & ~geo.sea.contain(carrier), carrier


def _carrier_around(
    geo: _Geography, points: NDArray, distances_m: tuple | NDArray, directions: int
) -> NDArray[np.float64]:
    """Carrier points at these distances in even directions, all of one point after another."""
    turn = np.repeat(np.arange(directions) * 2 * math.pi / directions, len(distances_m))
    far = np.tile(distances_m, directions)
    around = np.repeat(points, len(turn), axis=0)
    right, down = (np.tile(far * f(turn), len(points)) for f in (np.cos, np.sin))
    moved = geo.base.displacement
    return moved.carrier(*moved.positions(_shifted(geo.base.world, around, right, down)))


def _coast(geo: _Geography, points: NDArray, reach_m: float) -> NDArray[np.bool_]:
    """Whether the sea lies within reach, looked up in eight directions at two distances."""
    around = _carrier_around(geo, points, (reach_m / 2, reach_m), 8)
    return geo.sea.contain(around).reshape(len(points), -1).any(axis=1)


def _water_m(sources: tuple[FreshWater, FreshWater], carrier: NDArray) -> NDArray[np.float64]:
    """Carrier metres to lake or river water, at most WATER_REACH_M."""
    return np.minimum(*(source.distance_m(carrier) for source in sources))


def _clearance_m(geo: _Geography, sources: tuple, point: NDArray) -> float:
    """Metres on the ground from one point to lake or river water, at most WATER_REACH_M.

    The carrier is stretched against the ground, up to several times beside a river, so carrier
    metres would let a town touch it. Rivers are drawn a little wider than they are saved: a
    carrier metre from the water counts as wet.
    """
    radii = np.arange(1.0, WATER_REACH_M)
    around = _water_m(sources, _carrier_around(geo, point[None], radii, 64))
    wet = (around.reshape(-1, len(radii)) <= 1).any(axis=0)
    return float(radii[wet.argmax()]) if wet.any() else WATER_REACH_M


def _land_biome(
    base: WorldBackbone, sources: tuple, points: NDArray, carrier: NDArray
) -> NDArray[np.uint8]:
    """Biome IDs of the land itself: without water, rock or snow, which a season moves."""
    first, second = base.displacement.positions(points)
    near = proximity_at(base, sources, first, second, carrier)
    dampness = climate(base, carrier)
    noise = shore_noise(base, carrier, near)
    band, tundra, warm = bands_at(base, second, carrier)
    none = np.zeros(len(points), dtype=np.uint8)
    return classify(
        none,
        none,
        none.astype(bool),
        wetland_shore(near, dampness, noise),
        _moisture(dampness, near, noise, _drying(base, carrier), band),
        tundra,
        warm,
    )


def _coarse(
    geo: _Geography, points: NDArray, joined: NDArray, coast_m: float
) -> tuple[NDArray, NDArray, NDArray]:
    """Which points are settled land, their rank by backbone data, and their heights."""
    height, land, carrier = _ground(geo, points)
    land &= ~geo.fresh._lakes.contain(carrier)  # nearest to water, but a whole box may drown there
    biome = _land_biome(geo.base, (geo.fresh, None), points, carrier)
    rank = 1 - geo.fresh.distance_m(carrier) / WATER_REACH_M
    rank += WEIGHTS["coast"] * _coast(geo, points, coast_m) + WEIGHTS["river_join"] * joined
    return land & ~np.isin(biome, UNSETTLED_BIOMES), rank, height


def major_tile(geo: _Geography, tile: tuple[int, int, int]) -> tuple[int, int, int] | None:
    """The major tile of the block that holds `tile`, named from backbone data only."""
    lattice, size = geo.lattice, geo.lattice.block
    if size == 1:
        return tile
    face, column, row = tile[0], tile[1] // size, tile[2] // size
    name = f"{MAJORS_STREAM}:{lattice.faces[face]}:{column}:{row}"
    rng = step_rng(geo.base.world.seed, name)
    left, top = column * size, row * size
    right, bottom = min(left + size, lattice.columns), min(top + size, lattice.rows)
    columns = rng.integers(left, right, MAJOR_TILES)
    rows = rng.integers(top, bottom, MAJOR_TILES)
    f, i, j = geo.river_tiles.T
    own = (f == face) & (i >= left) & (i < right) & (j >= top) & (j < bottom)
    rivers = np.concatenate(
        [
            rng.permutation(np.flatnonzero(own & kind))[:most]
            for kind, most in zip(
                (geo.river_joins, ~geo.river_joins), MAJOR_RIVER_POINTS, strict=True
            )
        ]
    )
    points = np.concatenate(
        (lattice.points(face, columns + 0.5, rows + 0.5), geo.river_points[rivers])
    )
    joined = np.concatenate((np.zeros(MAJOR_TILES, dtype=bool), geo.river_joins[rivers]))
    fits, rank, _ = _coarse(geo, points, joined, MAJOR_COAST_M)
    rank += rng.uniform(0, MAJOR_TIE_BREAK, len(points))
    if not fits.any():
        return None
    best = int(np.where(fits, rank, -np.inf).argmax())
    return tuple(int(value) for value in lattice.tiles(points[best : best + 1])[0])


def _box_centre(
    geo: _Geography, tile: tuple[int, int, int], rng: np.random.Generator
) -> NDArray[np.float64] | None:
    """The middle of the box to search in a tile, chosen without fine water."""
    face, column, row = tile
    u, v = rng.uniform(*MIDDLE, (2, RANDOM_BOXES))
    rivers = np.flatnonzero((geo.river_tiles == tile).all(axis=1))[:RIVER_BOXES]
    points = np.concatenate(
        (geo.lattice.points(face, column + u, row + v), geo.river_points[rivers])
    )
    joined = np.concatenate((np.zeros(RANDOM_BOXES, dtype=bool), geo.river_joins[rivers]))
    fits, rank, _ = _coarse(geo, points, joined, BOX_COAST_M)
    if not fits.any():
        return None
    sides = [
        _ground(geo, _shifted(geo.base.world, points, np.float64(x), np.float64(y)))[0]
        for x, y in ((LEVEL_M, 0), (-LEVEL_M, 0), (0, LEVEL_M), (0, -LEVEL_M))
    ]
    rank -= np.ptp(sides, axis=0) / 10
    return points[int(np.where(fits, rank, -np.inf).argmax())]


def town_of(geo: _Geography, tile: tuple[int, int, int], major: bool = False) -> Town | None:
    """The town of a tile (face, column, row), or None: no luck, or no site that fits."""
    world, base = geo.base.world, geo.base
    tile_id = f"{geo.lattice.faces[tile[0]]}:{tile[1]}:{tile[2]}"
    rng = step_rng(world.seed, f"{TOWNS_STREAM}:{tile_id}")
    if rng.random() >= TOWN_CHANCE and not major:
        return None
    centre = _box_centre(geo, tile, rng)
    if centre is None:
        return None

    side = round(TOWN_BOX_M / GRID_M)
    offset = (np.arange(side) - (side - 1) / 2) * GRID_M
    down, right = (v.ravel() for v in np.meshgrid(offset, offset, indexing="ij"))
    grid = _shifted(world, np.repeat(centre[None], side**2, axis=0), right, down)
    height, land, carrier = _ground(geo, grid)
    water = query_water(base, carrier_windows(world, base, carrier, centre[0]), geo.cells)
    sources = geo.fresh, finer_water(world, geo.cells, water, geo.sea)
    distance = _water_m(sources, carrier)
    slope = np.degrees(
        np.arctan(np.hypot(*np.gradient(height.reshape(side, side), GRID_M)))
    ).ravel()
    biome = _land_biome(base, sources, grid, carrier)
    ground = land & (distance > 0) & (slope <= TOWN_SLOPE_DEG)
    ground &= ~np.isin(biome, UNSETTLED_BIOMES)

    # Only points whose whole footprint disc lies in the box: the rest of it would be unknown.
    reach = int(TOWN_RADIUS_M // GRID_M)
    disc = np.hypot(*np.mgrid[-reach : reach + 1, -reach : reach + 1]) * GRID_M <= TOWN_RADIUS_M
    inner = np.zeros((side, side), dtype=bool)
    inner[reach:-reach, reach:-reach] = True
    inner = np.flatnonzero(inner)

    def over_disc(values: NDArray) -> NDArray[np.float64]:
        windows = np.lib.stride_tricks.sliding_window_view(values.reshape(side, side), disc.shape)
        return windows[..., disc].mean(axis=-1).ravel()

    buildable, steepness = over_disc(ground), over_disc(slope)
    grid, carrier, distance = grid[inner], carrier[inner], distance[inner]
    fits = ground[inner] & (distance > WATER_CLEARANCE_M) & (buildable >= TOWN_BUILDABLE)
    fits &= geo.lattice.margin_m(tile, grid) >= TOWN_RADIUS_M
    if not fits.any():
        return None
    first, second = base.displacement.positions(grid)
    joins = _model_points(world, _joins(_rivers(water.features)))
    joined = np.zeros(len(grid), dtype=bool)
    for join in joins:
        joined |= _gap_m(base, carrier, join) <= JOIN_M
    coast = _coast(geo, grid, COAST_M)
    score = (
        WEIGHTS["water_nearness"] * (1 - distance / WATER_REACH_M)
        + WEIGHTS["flatness"] * np.maximum(1 - steepness / TOWN_SLOPE_DEG, 0)
        + WEIGHTS["coast"] * coast
        + WEIGHTS["river_join"] * joined
        + WEIGHTS["buildable"] * buildable
        + WEIGHTS["wetland"] * (biome[inner] == WETLAND)
        + WEIGHTS["snow"] * snow_at(base, first, second, carrier)
    )
    order = np.argsort(-score, kind="stable")  # the first in grid order wins a tie
    for best in order[fits[order]]:
        clearance = _clearance_m(geo, sources, grid[best])
        if clearance > WATER_CLEARANCE_M:
            return Town(
                tile_id,
                major,
                grid[best],
                float(first[best]),
                float(second[best]),
                bool(coast[best]),
                clearance,
            )
    return None


def _region_points(world: WorldDefinition, base: WorldBackbone, region: Region):
    """Undisplaced points of the pixel centres, a batch of rows at a time."""
    x = region.x_m + np.arange(region.width, dtype=float) + 0.5
    for start in range(0, region.height, ROW_BATCH):
        rows = slice(start, min(start + ROW_BATCH, region.height))
        y = region.y_m + np.arange(rows.start, rows.stop, dtype=float) + 0.5
        yield rows, base.displacement.points(*_positions(world, region, x[None, :], y[:, None]))


def _pixel(world: WorldDefinition, region: Region, town: Town) -> tuple[int, int]:
    """Column and row of the centre; on a wrapped world of its copy nearest to the region."""
    x, y = _segments(world, region, [(town.first, town.second)], False)[0][0]
    if world.boundary == "wrap_x":
        middle = region.x_m + region.width / 2
        x += round((middle - x) / world.width_m) * world.width_m
    return math.floor(x) - region.x_m, math.floor(y) - region.y_m


def region_settlements(
    world: WorldDefinition,
    region: Region,
    pixels: NDArray[np.uint16],
    category: NDArray[np.uint8],
    natural: NDArray[np.float64],
) -> tuple[list[dict], NDArray[np.uint8], NDArray[np.uint8]]:
    """The records, footprint mask and preview of a region, from what its export is made of.

    `natural` is the field kept by `generate_region` with a margin of at least one sample.
    """
    geo = _geography(world)
    # A footprint lies inside its tile, so only tiles with a pixel here can show one.
    tiles = {
        tuple(int(value) for value in tile)
        for _, points in _region_points(world, geo.base, region)
        for tile in np.unique(geo.lattice.tiles(points), axis=0)
    }
    majors = {tile: major_tile(geo, tile) == tile for tile in sorted(tiles)}
    found = [town_of(geo, tile, major) for tile, major in majors.items()]
    towns = sorted((t for t in found if t is not None), key=lambda town: town.settlement_id)

    spare = (natural.shape[0] - region.height) // 2 - 1
    natural = natural[spare : natural.shape[0] - spare, spare : natural.shape[1] - spare]
    slope = slope_degrees(_within_world(world, region, natural * world.height_range_m))
    buildable = (category == 0) & (slope <= TOWN_SLOPE_DEG)
    mask = np.zeros((region.height, region.width), dtype=np.uint8)
    preview = region_water_preview(pixels, category)
    shown = set()
    for rows, points in _region_points(world, geo.base, region):
        for town in towns:
            gap = _gap_m(geo.base, points, town.point).reshape(-1, region.width)
            disc = gap <= TOWN_RADIUS_M
            if not disc.any():
                continue
            shown.add(town.settlement_id)
            own, image = disc & buildable[rows], preview[rows]
            mask[rows][own] = LEGEND["town"]
            image[own] = np.rint(0.45 * image[own] + 0.55 * np.array(_FOOTPRINT))
            image[disc & (gap > TOWN_RADIUS_M - 5)] = _RING
            image[gap <= 9] = _RING
            image[gap <= 6] = _CENTRE

    records = []
    for town in towns:
        if town.settlement_id not in shown:
            continue
        x, y = _pixel(world, region, town)
        inside = 0 <= x < region.width and 0 <= y < region.height
        names = ("lon", "lat") if world.geometry == "sphere" else ("x_m", "y_m")
        ground = None
        if inside:
            ground = world.height_min_m + float(pixels[y, x]) / 65535 * world.height_range_m
        records.append(
            {
                "id": town.settlement_id,
                "kind": "town",
                "major": town.major,
                "world": dict(zip(names, (town.first, town.second), strict=True)),
                "x": x,
                "y": y,
                "radius_m": TOWN_RADIUS_M,
                "ground_m": ground,
                "coast": town.coast,
                "fresh_water_m": town.fresh_water_m,
            }
        )
    return records, mask, preview


def region_settlement_metadata(world: WorldDefinition, metadata: dict) -> dict:
    """Add the settlements and the constants behind them to the metadata of a region export."""
    lattice = town_lattice(world)
    omitted = [layer for layer in metadata["omitted_layers"] if layer != "settlements"]
    return metadata | {
        "omitted_layers": omitted,
        "settlements": {
            "layer": MASK_LAYER,
            "records": RECORDS_LAYER,
            "legend": LEGEND,
            "kinds_placed": ["town"],
            "mask": (
                "uint8; pixels within radius_m of a centre that are dry and whose natural slope "
                "over one metre is within the limit of the kind"
            ),
            "unsettled_biome_ids": list(UNSETTLED_BIOMES),
            "lattice": {
                "tile_m": TILE_M,
                "columns": lattice.columns,
                "rows": lattice.rows,
                "faces": list(lattice.faces),
                "spacing": "equal angles on each cube face"
                if world.geometry == "sphere"
                else "equal rectangles",
            },
            "majors": {
                "stream": MAJORS_STREAM,
                "block_tiles": lattice.block,
                "random_tiles": MAJOR_TILES,
                "river_joins_and_points": list(MAJOR_RIVER_POINTS),
                "coast_m": MAJOR_COAST_M,
                "tie_break": MAJOR_TIE_BREAK,
            },
            "town": {
                "stream": TOWNS_STREAM,
                "chance": TOWN_CHANCE,
                "radius_m": TOWN_RADIUS_M,
                "max_slope_degrees": TOWN_SLOPE_DEG,
                "min_buildable_share": TOWN_BUILDABLE,
                "box_m": TOWN_BOX_M,
                "grid_m": GRID_M,
                "box_centres": {
                    "part_of_tile": list(MIDDLE),
                    "random": RANDOM_BOXES,
                    "on_rivers": RIVER_BOXES,
                    "level_ground_m": LEVEL_M,
                    "coast_m": BOX_COAST_M,
                },
                "water_clearance_m": WATER_CLEARANCE_M,
                "coast_m": COAST_M,
                "river_join_m": JOIN_M,
                "weights": WEIGHTS,
            },
        },
    }


def region_settlement_document(world: WorldDefinition, region: Region, records: list[dict]) -> dict:
    """The settlements.json payload."""
    return {
        "format": "regional-settlements-v1",
        "world_id": world.world_id,
        "seed": world.seed,
        "generator_version": world.generator_version,
        "grid": asdict(region),
        "settlements": records,
    }
