"""Settlements of a saved world: towns, villages and fortresses on a fixed world lattice; no I/O.

A settlement depends on the world and on its own lattice tile alone, and may be dropped for the town
or fortress of the same town tile, so every region that shows it gives the same place. Nothing here
reads a season.
"""

import math
from collections import Counter
from collections.abc import Callable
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
from pixel_world.overview import ROW_BATCH, world_to_overview
from pixel_world.region_water import _segments, region_water_preview
from pixel_world.regional import Region, _positions, _terrain_field, carrier_windows
from pixel_world.seeds import step_rng
from pixel_world.water_refinement import (
    CellState,
    RefinedWater,
    WaterWindow,
    query_water,
    river_levels,
)
from pixel_world.world import WorldDefinition
from pixel_world.world_water import FACE_ORDER, WorldBackbone

MASK_LAYER = "settlements.png"
RECORDS_LAYER = "settlements.json"
SETTLEMENT_PREVIEW_LAYER = "settlements-preview.png"
LEGEND = {"none": 0, "village": 1, "town": 2, "fortress": 3}

# Biomes no town and no village stands on; fortresses may.
UNSETTLED_BIOMES = (DESERT, TUNDRA)

TILE_M = 8000.0
MAJOR_BLOCKS = {"flat": 16, "sphere": 4}  # at most, along the long axis or a cube-face edge
MAJORS_STREAM = "settlements.majors"
MAJOR_TILES = 48  # random tiles a block looks at, besides those on backbone rivers
MAJOR_RIVER_POINTS = (8, 16)  # joins, other points
MAJOR_COAST_M = 4000.0
MAJOR_TIE_BREAK = 0.5

GRID_M = 32.0
SAMPLE = 16  # every so many pixels are asked which boxes a region is near
MIDDLE = (0.2, 0.8)  # box centres lie in this part of a tile
RANDOM_BOXES, RIVER_BOXES = 12, 8
RIVER_STEP_M = 200.0  # between the points looked at on small rivers
RIVER_PART = (0.1, 0.9)  # of a tile, where they are looked at
SURROUNDINGS_M = 200.0  # level or high ground is judged against the ground this far to each side
PROMINENCE_M = 5.0  # this far above its surroundings a place is as high as can be
BOX_COAST_M = 512.0
WATER_CLEARANCE_M = 24.0
COAST_M = 256.0
JOIN_M = WATER_REACH_M  # further off, a join could be missing from the water query


@dataclass(frozen=True, eq=False)
class Kind:
    """What the settlements of one kind need and prefer."""

    name: str
    stream: str
    split: int  # its tiles along the side of a town tile
    chance: float
    radius_m: float
    slope_deg: float
    buildable: float  # least share of the footprint disc
    box_m: float
    unsettled_biomes: tuple[int, ...]
    clear_of_m: dict[str, float]  # nearer to these of its town tile, it is dropped
    weights: dict[str, float]
    small_rivers: bool  # whether its box is sought on rivers finer than the backbone, too
    colour: tuple[int, int, int]  # of the preview
    outline: tuple[int, int, int]


_HOMES = {
    "water_nearness": 1.5,
    "flatness": 1.0,
    "coast": 0.7,
    "river_join": 0.7,
    "buildable": 1.0,
    "wetland": -0.5,
    "snow": -1.0,
}
TOWN = Kind(
    name="town",
    stream="settlements.towns",
    split=1,
    chance=0.5,
    radius_m=200.0,
    slope_deg=8.0,
    buildable=0.7,
    box_m=1024.0,
    unsettled_biomes=UNSETTLED_BIOMES,
    clear_of_m={},
    weights=_HOMES,
    small_rivers=False,
    colour=(214, 72, 48),
    outline=(150, 16, 16),
)
FORTRESS = Kind(
    name="fortress",
    stream="settlements.fortresses",
    split=1,
    chance=0.25,
    radius_m=50.0,
    slope_deg=25.0,
    buildable=0.5,
    box_m=512.0,
    unsettled_biomes=(),
    clear_of_m={"town": 600.0},
    weights={
        "prominence": 2.0,
        "water_nearness": 0.5,
        "coast": 0.5,
        "river_join": 0.5,
        "buildable": 0.5,
        "snow": -1.0,
    },
    small_rivers=False,
    colour=(150, 60, 220),
    outline=(70, 0, 130),
)
VILLAGE = Kind(
    name="village",
    stream="settlements.villages",
    split=4,
    chance=0.4,
    radius_m=100.0,
    slope_deg=12.0,
    buildable=0.7,
    box_m=512.0,
    unsettled_biomes=UNSETTLED_BIOMES,
    clear_of_m={"town": 500.0, "fortress": 500.0},
    weights=_HOMES,
    small_rivers=True,
    colour=(250, 205, 40),
    outline=(140, 90, 0),
)
KINDS = {kind.name: kind for kind in (TOWN, FORTRESS, VILLAGE)}
# Of the overview's preview, in its pixels: radius and colour, from the rim inwards.
# The dot comes last, so towns that crowd can still be counted.
MARKER = ((4.0, (40, 0, 0)), (3.2, (255, 255, 255)), (2.3, (214, 30, 30)), (0.0, (255, 255, 255)))


def check_region_settlements(world: WorldDefinition, settlements: bool) -> None:
    """Reject an unsupported request before any generation or write."""
    if settlements and world.hydrology.model == "none":
        raise ValueError(
            "settlements are unavailable for a world without hydrology; "
            "drop --settlements, or create a project with --hydrology hierarchical"
        )


@dataclass(frozen=True)
class Lattice:
    """Tiles of a world: equal rectangles, or squares of equal angles on the faces of a cube.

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
class Settlement:
    """Its kind and tile, whether it is major, its real position and what the site is like."""

    kind: Kind
    tile_id: str
    major: bool
    point: NDArray[np.float64]  # as of `Displacement.points`
    first: float
    second: float
    coast: bool
    fresh_water_m: float

    @property
    def settlement_id(self) -> str:
        return f"{self.kind.name}:{self.tile_id}"


@dataclass(frozen=True)
class _Tiling:
    """A lattice and the points on backbone rivers in the middle of its tiles, joins first."""

    lattice: Lattice
    river_points: NDArray[np.float64]
    river_joins: NDArray[np.bool_]
    river_tiles: NDArray[np.int64]


@dataclass(frozen=True, eq=False)
class _Geography:
    """What choosing sites reads of a world's backbone, built once per world."""

    tilings: dict[int, _Tiling]  # by tiles along the side of a town tile
    base: WorldBackbone
    cells: tuple[CellState, ...]
    sea: _Areas
    fresh: FreshWater

    @property
    def lattice(self) -> Lattice:
        """The town tiles."""
        return self.tilings[1].lattice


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


def _river_points(
    base: WorldBackbone, rivers: dict, step_m: float = math.inf, near: Callable | None = None
) -> tuple[NDArray[np.float64], NDArray[np.bool_]]:
    """Points on rivers, joins first, and which are joins; between those at most step_m apart.

    `near` picks the carrier points worth placing in the world, which costs time.
    """
    joins = _model_points(base.world, _joins(rivers))
    places = [joins]
    for _, river in sorted(rivers.items()):
        line = _model_points(base.world, river.geometry)
        # Also across a wrap join or the antimeridian.
        step = base.displacement._wrapped(line[1:] - line[:-1])
        length = np.linalg.norm(step, axis=1) * (base.world.radius_m or 1.0)
        for part in range(count := max(1, math.ceil(length.max() / step_m))):
            places.append(base.displacement._step(line[:-1], step * ((part + 0.5) / count)))
    places = np.concatenate(places)
    joined = np.arange(len(places)) < len(joins)
    if near is not None:
        keep = near(places)
        places, joined = places[keep], joined[keep]
    return base.displacement.real(places, 1.0), joined


def _inside(
    lattice: Lattice, points: NDArray[np.float64], part: tuple[float, float]
) -> NDArray[np.bool_]:
    """Which points lie in this part of whatever tile they are in, along both axes."""
    _, u, v = lattice.locate(points)
    low, high = part
    return np.all([(low <= t % 1) & (t % 1 <= high) for t in (u, v)], axis=0)


@lru_cache(maxsize=1)
def _geography(world: WorldDefinition) -> _Geography:
    base, cells = water_model(world)
    sea, fresh = backbone_water(world, cells)
    rivers = _rivers(f for c in cells for f in c.inherited)
    points, joined = _river_points(base, rivers)
    tilings = {}
    for split in sorted({kind.split for kind in KINDS.values()}):
        lattice = town_lattice(world)
        lattice = Lattice(world, split * lattice.columns, split * lattice.rows)
        keep = _inside(lattice, points, MIDDLE)
        kept = points[keep]
        tilings[split] = _Tiling(lattice, kept, joined[keep], lattice.tiles(kept))
    return _Geography(tilings, base, cells, sea, fresh)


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


def _surroundings(geo: _Geography, points: NDArray) -> NDArray[np.float64]:
    """Natural heights at SURROUNDINGS_M to the four sides of points, one row per side."""
    far = SURROUNDINGS_M
    return np.stack(
        [
            _ground(geo, _shifted(geo.base.world, points, np.float64(x), np.float64(y)))[0]
            for x, y in ((far, 0), (-far, 0), (0, far), (0, -far))
        ]
    )


def _prominence(height: NDArray, sides: NDArray) -> NDArray[np.float64]:
    """Height above the mean of the surroundings: 1 from PROMINENCE_M on, negative in a hollow."""
    return np.clip((height - sides.mean(axis=0)) / PROMINENCE_M, -1, 1)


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
    band, *lines = bands_at(base, second, carrier)
    none = np.zeros(len(points), dtype=np.uint8)
    return classify(
        none,
        none,
        none.astype(bool),
        wetland_shore(near, dampness, noise),
        _moisture(dampness, near, noise, _drying(base, carrier), band),
        *lines,
    )


def _coarse(
    geo: _Geography,
    kind: Kind,
    points: NDArray,
    joined: NDArray,
    coast_m: float,
    finer: FreshWater | None = None,
) -> tuple[NDArray, NDArray, NDArray]:
    """Which points are land for this kind, their rank by backbone data, and their heights.

    `finer` is the water of the tile beyond the backbone, if it was looked up.
    """
    height, land, carrier = _ground(geo, points)
    distance = np.full(len(points), WATER_REACH_M)
    for source in (geo.fresh, finer) if finer else (geo.fresh,):
        # Nearest to water, but a whole box may drown in a lake.
        land &= ~source._lakes.contain(carrier)
        distance = np.minimum(distance, source.distance_m(carrier))
    biome = _land_biome(geo.base, (geo.fresh, finer), points, carrier)
    rank = 1 - distance / WATER_REACH_M
    weights = kind.weights
    rank += weights["coast"] * _coast(geo, points, coast_m) + weights["river_join"] * joined
    return land & ~np.isin(biome, kind.unsettled_biomes), rank, height


def major_tile(geo: _Geography, tile: tuple[int, int, int]) -> tuple[int, int, int] | None:
    """The major tile of the block that holds `tile`, named from backbone data only."""
    towns = geo.tilings[1]
    lattice, size = towns.lattice, towns.lattice.block
    if size == 1:
        return tile
    face, column, row = tile[0], tile[1] // size, tile[2] // size
    name = f"{MAJORS_STREAM}:{lattice.faces[face]}:{column}:{row}"
    rng = step_rng(geo.base.world.seed, name)
    left, top = column * size, row * size
    right, bottom = min(left + size, lattice.columns), min(top + size, lattice.rows)
    columns = rng.integers(left, right, MAJOR_TILES)
    rows = rng.integers(top, bottom, MAJOR_TILES)
    f, i, j = towns.river_tiles.T
    own = (f == face) & (i >= left) & (i < right) & (j >= top) & (j < bottom)
    rivers = np.concatenate(
        [
            rng.permutation(np.flatnonzero(own & kind))[:most]
            for kind, most in zip(
                (towns.river_joins, ~towns.river_joins), MAJOR_RIVER_POINTS, strict=True
            )
        ]
    )
    points = np.concatenate(
        (lattice.points(face, columns + 0.5, rows + 0.5), towns.river_points[rivers])
    )
    joined = np.concatenate((np.zeros(MAJOR_TILES, dtype=bool), towns.river_joins[rivers]))
    fits, rank, _ = _coarse(geo, TOWN, points, joined, MAJOR_COAST_M)
    rank += rng.uniform(0, MAJOR_TIE_BREAK, len(points))
    if not fits.any():
        return None
    best = int(np.where(fits, rank, -np.inf).argmax())
    return tuple(int(value) for value in lattice.tiles(points[best : best + 1])[0])


def _tile_id(lattice: Lattice, tile: tuple[int, int, int]) -> str:
    return f"{lattice.faces[tile[0]]}:{tile[1]}:{tile[2]}"


def _tile_rivers(
    geo: _Geography, lattice: Lattice, tile: tuple[int, int, int]
) -> tuple[FreshWater, NDArray[np.float64], NDArray[np.bool_]]:
    """The finer water of a tile, points on all rivers in it, and which of them are joins.

    Every river is there: the query stops where only small lakes would follow, so it is cheap.
    """
    world, base, (face, column, row) = geo.base.world, geo.base, tile
    across = np.linspace(*RIVER_PART, 5)
    u, v = (side.ravel() for side in np.meshgrid(column + across, row + across))
    middle = lattice.points(face, u, v)
    carrier = base.displacement.carrier(*base.displacement.positions(middle))
    windows = carrier_windows(world, base, carrier, middle[:, 0])
    water = query_water(base, windows, geo.cells, river_levels(base))
    centre = carrier[len(carrier) // 2]
    reach = _gap_m(base, carrier, centre).max()
    points, joined = _river_points(
        base,
        _rivers(water.features),
        RIVER_STEP_M,
        lambda places: _gap_m(base, places, centre) <= reach,
    )
    own = (lattice.tiles(points) == tile).all(axis=1) & _inside(lattice, points, RIVER_PART)
    return finer_water(world, geo.cells, water, geo.sea), points[own], joined[own]


def _box_centre(
    geo: _Geography, kind: Kind, tile: tuple[int, int, int], major: bool = False
) -> NDArray[np.float64] | None:
    """The middle of the box to search in a tile, chosen before the box is refined, or None."""
    tiling = geo.tilings[kind.split]
    rng = step_rng(geo.base.world.seed, f"{kind.stream}:{_tile_id(tiling.lattice, tile)}")
    if rng.random() >= kind.chance and not major:
        return None
    face, column, row = tile
    u, v = rng.uniform(*MIDDLE, (2, RANDOM_BOXES))
    rivers = np.flatnonzero((tiling.river_tiles == tile).all(axis=1))
    finer, on_rivers, joins = None, tiling.river_points[rivers], tiling.river_joins[rivers]
    if kind.small_rivers:
        finer, on_rivers, joins = _tile_rivers(geo, tiling.lattice, tile)
        mixed = rng.permutation(len(joins))  # or all would lie on one river
        mixed = mixed[np.argsort(~joins[mixed], kind="stable")]
        on_rivers, joins = on_rivers[mixed], joins[mixed]
    points = np.concatenate(
        (tiling.lattice.points(face, column + u, row + v), on_rivers[:RIVER_BOXES])
    )
    joined = np.concatenate((np.zeros(RANDOM_BOXES, dtype=bool), joins[:RIVER_BOXES]))
    fits, rank, height = _coarse(geo, kind, points, joined, BOX_COAST_M, finer)
    if not fits.any():
        return None
    sides = _surroundings(geo, points)
    if "prominence" in kind.weights:
        rank += kind.weights["prominence"] * _prominence(height, sides)
    else:
        rank -= np.ptp(sides, axis=0) / 10
    return points[int(np.where(fits, rank, -np.inf).argmax())]


def _covers(water: RefinedWater, windows: tuple[WaterWindow, ...]) -> bool:
    """Whether a query holds everything these windows ask for."""
    return all(
        any(
            own.face == asked.face
            and own.x_min <= asked.x_min
            and own.y_min <= asked.y_min
            and own.x_max >= asked.x_max
            and own.y_max >= asked.y_max
            for own in water.windows
        )
        for asked in windows
    )


def _best_site(
    geo: _Geography,
    kind: Kind,
    tile: tuple[int, int, int],
    major: bool,
    centre: NDArray[np.float64],
    known: RefinedWater | None = None,
) -> Settlement | None:
    """The best site in the box around `centre`, or None if none fits.

    `known` is water already queried; it is used where it covers the box and changes no result.
    """
    world, base, lattice = geo.base.world, geo.base, geo.tilings[kind.split].lattice
    side = round(kind.box_m / GRID_M)
    offset = (np.arange(side) - (side - 1) / 2) * GRID_M
    down, right = (v.ravel() for v in np.meshgrid(offset, offset, indexing="ij"))
    grid = _shifted(world, np.repeat(centre[None], side**2, axis=0), right, down)
    height, land, carrier = _ground(geo, grid)
    windows = carrier_windows(world, base, carrier, centre[0])
    shared = known is not None and _covers(known, windows)
    water = known if shared else query_water(base, windows, geo.cells)
    sources = geo.fresh, finer_water(world, geo.cells, water, geo.sea)
    distance = _water_m(sources, carrier)
    slope = np.degrees(
        np.arctan(np.hypot(*np.gradient(height.reshape(side, side), GRID_M)))
    ).ravel()
    biome = _land_biome(base, sources, grid, carrier)
    ground = land & (distance > 0) & (slope <= kind.slope_deg)
    ground &= ~np.isin(biome, kind.unsettled_biomes)

    # Only points whose whole footprint disc lies in the box: the rest of it would be unknown.
    reach = int(kind.radius_m // GRID_M)
    disc = np.hypot(*np.mgrid[-reach : reach + 1, -reach : reach + 1]) * GRID_M <= kind.radius_m
    inner = np.zeros((side, side), dtype=bool)
    inner[reach:-reach, reach:-reach] = True
    inner = np.flatnonzero(inner)

    def over_disc(values: NDArray) -> NDArray[np.float64]:
        windows = np.lib.stride_tricks.sliding_window_view(values.reshape(side, side), disc.shape)
        return windows[..., disc].mean(axis=-1).ravel()

    buildable, steepness = over_disc(ground), over_disc(slope)
    grid, carrier, distance = grid[inner], carrier[inner], distance[inner]
    fits = ground[inner] & (distance > WATER_CLEARANCE_M) & (buildable >= kind.buildable)
    fits &= lattice.margin_m(tile, grid) >= kind.radius_m
    if not fits.any():
        return None
    first, second = base.displacement.positions(grid)
    joins = _model_points(world, _joins(_rivers(water.features)))
    joined = np.zeros(len(grid), dtype=bool)
    for join in joins:
        joined |= _gap_m(base, carrier, join) <= JOIN_M
    coast = _coast(geo, grid, COAST_M)
    terms = {
        "water_nearness": 1 - distance / WATER_REACH_M,
        "flatness": np.maximum(1 - steepness / kind.slope_deg, 0),
        "coast": coast,
        "river_join": joined,
        "buildable": buildable,
        "wetland": biome[inner] == WETLAND,
        "snow": snow_at(base, first, second, carrier),
    }
    if "prominence" in kind.weights:
        terms["prominence"] = _prominence(height[inner], _surroundings(geo, grid))
    score = sum(weight * terms[name] for name, weight in kind.weights.items())
    order = np.argsort(-score, kind="stable")  # the first in grid order wins a tie
    for best in order[fits[order]]:
        clearance = _clearance_m(geo, sources, grid[best])
        if clearance > WATER_CLEARANCE_M:
            return Settlement(
                kind,
                _tile_id(lattice, tile),
                major,
                grid[best],
                float(first[best]),
                float(second[best]),
                bool(coast[best]),
                clearance,
            )
    return None


def _box_reach_m(kind: Kind) -> float:
    """How far from its box centre a footprint can reach: the box holds the whole disc."""
    return kind.box_m / math.sqrt(2)


class Sites:
    """The settlements of a world, each found when first asked for."""

    def __init__(self, geo: _Geography, known: RefinedWater | None = None) -> None:
        self.geography = self._geo = geo
        self.known = known
        self._centres, self._placed = {}, {}

    def _major(self, kind: Kind, tile: tuple[int, int, int]) -> bool:
        return kind.name == TOWN.name and major_tile(self._geo, tile) == tile

    def box_centre(self, kind: Kind, tile: tuple[int, int, int]) -> NDArray[np.float64] | None:
        """The middle of the box a tile's settlement lies in, known without a water query."""
        key = kind.name, tile
        if key not in self._centres:
            major = self._major(kind, tile)
            self._centres[key] = _box_centre(self._geo, kind, tile, major), major
        return self._centres[key][0]

    def at(self, kind: Kind, tile: tuple[int, int, int]) -> Settlement | None:
        """The settlement of a tile (face, column, row), or None: no luck, no site, or dropped."""
        key = kind.name, tile
        if key not in self._placed:
            self._placed[key] = self._find(kind, tile)
        return self._placed[key]

    def _find(self, kind: Kind, tile: tuple[int, int, int]) -> Settlement | None:
        centre = self.box_centre(kind, tile)
        if centre is None:
            return None
        major = self._centres[kind.name, tile][1]
        site = _best_site(self._geo, kind, tile, major, centre, self.known)
        if site is None:
            return None
        home = tile[0], tile[1] // kind.split, tile[2] // kind.split
        for name, least in kind.clear_of_m.items():
            other = KINDS[name]
            box = self.box_centre(other, home)
            # Most are too far away whatever their site: no need to look for it.
            if box is None or self._gap(site.point, box) >= least + _box_reach_m(other):
                continue
            rival = self.at(other, home)
            if rival is not None and self._gap(site.point, rival.point) < least:
                return None
        return site

    def _gap(self, point: NDArray, other: NDArray) -> float:
        return float(_gap_m(self._geo.base, point[None], other)[0])


def world_sites(world: WorldDefinition, water: RefinedWater | None = None) -> Sites:
    """The settlements of a world. `water`, such as a region's own query, only saves time."""
    return Sites(_geography(world), water)


def _region_points(world: WorldDefinition, base: WorldBackbone, region: Region):
    """Undisplaced points of the pixel centres, a batch of rows at a time."""
    x = region.x_m + np.arange(region.width, dtype=float) + 0.5
    for start in range(0, region.height, ROW_BATCH):
        rows = slice(start, min(start + ROW_BATCH, region.height))
        y = region.y_m + np.arange(rows.start, rows.stop, dtype=float) + 0.5
        yield rows, base.displacement.points(*_positions(world, region, x[None, :], y[:, None]))


def _pixel(world: WorldDefinition, region: Region, site: Settlement) -> tuple[int, int]:
    """Column and row of the centre; on a wrapped world of its copy nearest to the region."""
    x, y = _segments(world, region, [(site.first, site.second)], False)[0][0]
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
    sites: Sites,
) -> tuple[list[dict], NDArray[np.uint8], NDArray[np.uint8]]:
    """The records, footprint mask and preview of a region, from what its export is made of.

    `natural` is the field kept by `generate_region` with a margin of at least one sample.
    """
    geo = sites.geography
    # A footprint lies inside its tile, so only tiles with a pixel here can show one.
    finest = max(kind.split for kind in KINDS.values())
    tiles, sample = set(), []
    for _, points in _region_points(world, geo.base, region):
        found = np.unique(geo.tilings[finest].lattice.tiles(points), axis=0)
        tiles |= {tuple(int(value) for value in tile) for tile in found}
        sample.append(points.reshape(-1, region.width, points.shape[1])[::SAMPLE, ::SAMPLE])
    sample = np.concatenate([part.reshape(-1, part.shape[-1]) for part in sample])
    near = []
    for kind in KINDS.values():
        wider = finest // kind.split
        for tile in sorted({(face, i // wider, j // wider) for face, i, j in tiles}):
            centre = sites.box_centre(kind, tile)
            # Every pixel lies within two sample steps of a sampled one.
            reach = _box_reach_m(kind) + 2 * SAMPLE
            if centre is None or _gap_m(geo.base, sample, centre).min() > reach:
                continue
            near.append(sites.at(kind, tile))
    placed = sorted((site for site in near if site), key=lambda site: site.settlement_id)

    spare = (natural.shape[0] - region.height) // 2 - 1
    natural = natural[spare : natural.shape[0] - spare, spare : natural.shape[1] - spare]
    slope = slope_degrees(_within_world(world, region, natural * world.height_range_m))
    mask = np.zeros((region.height, region.width), dtype=np.uint8)
    preview = region_water_preview(pixels, category)
    shown = set()
    for rows, points in _region_points(world, geo.base, region):
        for site in placed:
            kind = site.kind
            gap = _gap_m(geo.base, points, site.point).reshape(-1, region.width)
            disc = gap <= kind.radius_m
            if not disc.any():
                continue
            shown.add(site.settlement_id)
            own = disc & (category[rows] == 0) & (slope[rows] <= kind.slope_deg)
            image = preview[rows]
            mask[rows][own] = LEGEND[kind.name]
            image[own] = np.rint(0.45 * image[own] + 0.55 * np.array(kind.colour))
            image[disc & (gap > kind.radius_m - 5)] = kind.outline
            image[gap <= 9] = kind.outline
            image[gap <= 6] = (255, 255, 255)

    records = []
    for site in placed:
        if site.settlement_id not in shown:
            continue
        x, y = _pixel(world, region, site)
        inside = 0 <= x < region.width and 0 <= y < region.height
        ground = None
        if inside:
            ground = world.height_min_m + float(pixels[y, x]) / 65535 * world.height_range_m
        records.append(_record(world, site, x, y, ground))
    return records, mask, preview


@lru_cache(maxsize=1)
def major_tiles(geo: _Geography) -> list[tuple[int, int, int]]:
    """The major tile of every block that has one, from backbone data only."""
    lattice, size = geo.lattice, geo.lattice.block
    blocks = (
        (face, column, row)
        for face in range(len(lattice.faces))
        for column in range(0, lattice.columns, size)
        for row in range(0, lattice.rows, size)
    )
    return [tile for block in blocks if (tile := major_tile(geo, block)) is not None]


def major_towns(
    world: WorldDefinition, progress: Callable[[int, int], None] | None = None
) -> list[Settlement]:
    """The town of every major tile that has a fitting site, sorted by ID.

    `progress` is told how many of the major tiles are done, first none of them.
    """
    geo = _geography(world)
    tiles = major_tiles(geo)
    sites, towns = Sites(geo), []
    for done, tile in enumerate(tiles):
        if progress:
            progress(done, len(tiles))
        towns.append(sites.at(TOWN, tile))
    if progress:
        progress(len(tiles), len(tiles))
    return sorted((town for town in towns if town), key=lambda town: town.settlement_id)


def _overview_pixel(world: WorldDefinition, town: Settlement, shape: tuple) -> tuple[int, int]:
    x, y = world_to_overview(world, town.first, town.second)
    return min(int(x), shape[1] - 1), min(int(y), shape[0] - 1)


def overview_settlement_preview(
    world: WorldDefinition, image: NDArray[np.uint8], towns: list[Settlement]
) -> NDArray[np.uint8]:
    """A map with a marker on every town; where markers meet, each keeps its dot."""
    image = image.copy()
    places = [_overview_pixel(world, town, image.shape) for town in towns]
    wraps = world.geometry == "sphere" or world.boundary == "wrap_x"
    down, right = np.mgrid[-4:5, -4:5]
    for reach, colour in MARKER:
        disc = np.hypot(down, right) <= reach
        for x, y in places:
            rows, columns = y + down[disc], x + right[disc]
            if wraps:
                columns = columns % image.shape[1]
            shown = (rows >= 0) & (rows < image.shape[0])
            shown &= (columns >= 0) & (columns < image.shape[1])
            image[rows[shown], columns[shown]] = colour
    return image


def _record(
    world: WorldDefinition, site: Settlement, x: int, y: int, ground_m: float | None
) -> dict:
    names = ("lon", "lat") if world.geometry == "sphere" else ("x_m", "y_m")
    return {
        "id": site.settlement_id,
        "kind": site.kind.name,
        "major": site.major,
        "world": dict(zip(names, (site.first, site.second), strict=True)),
        "x": x,
        "y": y,
        "radius_m": site.kind.radius_m,
        "ground_m": ground_m,
        "coast": site.coast,
        "fresh_water_m": site.fresh_water_m,
    }


def _document(world: WorldDefinition, name: str, grid: dict, records: list[dict]) -> dict:
    return {
        "format": name,
        "world_id": world.world_id,
        "seed": world.seed,
        "generator_version": world.generator_version,
        "grid": grid,
        "settlements": records,
    }


def overview_settlement_document(
    world: WorldDefinition, shape: tuple[int, int], towns: list[Settlement]
) -> dict:
    """The settlements.json payload of the overview; a sample there is not a town's ground."""
    records = [_record(world, town, *_overview_pixel(world, town, shape), None) for town in towns]
    grid = {"rows": shape[0], "columns": shape[1]}
    return _document(world, "overview-settlements-v1", grid, records)


def overview_settlement_metadata(world: WorldDefinition, metadata: dict) -> dict:
    """Add the major towns and the constants behind them to the metadata of an overview export."""
    return _with_settlements(
        world,
        metadata,
        (TOWN,),
        {"records": RECORDS_LAYER, "listed": "the towns of major tiles only"},
    )


def region_settlement_metadata(world: WorldDefinition, metadata: dict) -> dict:
    """Add the settlements and the constants behind them to the metadata of a region export."""
    layer = {
        "layer": MASK_LAYER,
        "records": RECORDS_LAYER,
        "legend": LEGEND,
        "mask": (
            "uint8; pixels within radius_m of a centre that are dry and whose natural slope "
            "over one metre is within the limit of the kind"
        ),
    }
    return _with_settlements(world, metadata, tuple(KINDS.values()), layer)


def _with_settlements(
    world: WorldDefinition, metadata: dict, kinds: tuple[Kind, ...], outputs: dict
) -> dict:
    lattice = town_lattice(world)
    omitted = [layer for layer in metadata["omitted_layers"] if layer != "settlements"]
    return metadata | {
        "omitted_layers": omitted,
        "settlements": outputs
        | {
            "kinds_placed": [kind.name for kind in kinds],
            "unsettled_biome_ids": list(UNSETTLED_BIOMES),
            "lattice": {
                "tile_m": TILE_M,
                "columns": lattice.columns,
                "rows": lattice.rows,
                "faces": list(lattice.faces),
                "spacing": "equal angles on each cube face"
                if world.geometry == "sphere"
                else "equal rectangles",
                "village_tiles_per_side": VILLAGE.split,
            },
            "majors": {
                "stream": MAJORS_STREAM,
                "block_tiles": lattice.block,
                "random_tiles": MAJOR_TILES,
                "river_joins_and_points": list(MAJOR_RIVER_POINTS),
                "coast_m": MAJOR_COAST_M,
                "tie_break": MAJOR_TIE_BREAK,
            },
            **{kind.name: _kind_metadata(kind) for kind in kinds},
        },
    }


def _kind_metadata(kind: Kind) -> dict:
    boxes = {
        "part_of_tile": list(MIDDLE),
        "random": RANDOM_BOXES,
        "on_rivers": RIVER_BOXES,
        "coast_m": BOX_COAST_M,
    }
    if kind.small_rivers:
        boxes["small_rivers"] = {"step_m": RIVER_STEP_M, "part_of_tile": list(RIVER_PART)}
    high = "prominence" in kind.weights
    if not high:
        boxes["level_ground_m"] = SURROUNDINGS_M
    values = {
        "stream": kind.stream,
        "chance": kind.chance,
        "radius_m": kind.radius_m,
        "max_slope_degrees": kind.slope_deg,
        "min_buildable_share": kind.buildable,
        "unsettled_biome_ids": list(kind.unsettled_biomes),
        "dropped_within_m_of": kind.clear_of_m,
        "box_m": kind.box_m,
        "grid_m": GRID_M,
        "box_centres": boxes,
        "water_clearance_m": WATER_CLEARANCE_M,
        "coast_m": COAST_M,
        "river_join_m": JOIN_M,
        "weights": kind.weights,
    }
    if high:
        values["prominence"] = {"distance_m": SURROUNDINGS_M, "full_m": PROMINENCE_M}
    return values


def region_settlement_document(world: WorldDefinition, region: Region, records: list[dict]) -> dict:
    """The settlements.json payload of a region."""
    return _document(world, "regional-settlements-v1", asdict(region), records)
