"""The major roads of a world: one line between neighbouring major towns on the overview; no I/O.

One search over the overview pixels starts at the nodes of all major tiles at once. Where the areas
of two nodes touch, the cheapest way through there links them. Lines that share pixels share their
curve, so a fork is one road up to the point where it parts.
"""

import heapq
import math
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from pixel_world.overview import overview_shape, sample_positions, world_to_overview
from pixel_world.roads import (
    _MOVES,
    LEAST_COST,
    ROAD_COLOURS,
    ROAD_LEGEND,
    ROAD_RECORDS_LAYER,
    ROADS_LAYER,
    Major,
    Network,
    Tile,
)
from pixel_world.seeds import step_rng
from pixel_world.settlements import Sites, _geography, _tile_id, major_tiles
from pixel_world.world import WorldDefinition
from pixel_world.world_overview_water import overview_water_preview

MAJOR_STREAM = "roads.major"
# Costs per metre, and lengths in overview pixels.
WANDER_PX = {40.0: 0.9, 12.0: 0.45}  # noise lengths and their share of the cost
CLIMB_COST, MAX_CLIMB = 0.4, 3.0  # per mean steepness of the land, and at most so many of them
RIVER_COST, SHORE_COST = 4.0, 1.0  # on a river pixel, beside sea or a lake
START_PX = 3  # a town on a water pixel starts at a dry one this near
POINTS_PER_PX = 4
ROUND_PX = 2.5  # standard deviation of the rounding along a line
TILE_STEPS = 16  # points of a line looked at along the side of a town tile
TOWN_MARKER = ((3.0, (255, 255, 255)), (2.0, (60, 20, 10)))  # radii in pixels
CLIP_SHARE = 0.2  # a line that cuts off less of a tile than this share of its side goes past it


@dataclass(frozen=True)
class MajorLine:
    """A road between two major tiles, lower address first, as metres or longitude and latitude."""

    start: Tile
    end: Tile
    points: NDArray[np.float64]


def check_road_overview(world: WorldDefinition, roads: bool) -> None:
    """Reject an unsupported request before any generation or write."""
    if roads and world.hydrology.model == "none":
        raise ValueError(
            "roads are unavailable for a world without hydrology; "
            "drop --roads, or create a project with --hydrology hierarchical"
        )


def _wraps(world: WorldDefinition) -> bool:
    return world.geometry == "sphere" or world.boundary == "wrap_x"


def _pixel_cost(
    world: WorldDefinition, network: Network, pixels: NDArray, water: NDArray
) -> NDArray[np.float64]:
    """What a metre costs on each overview pixel; infinite on sea and lakes."""
    rows, columns = water.shape
    first, second = sample_positions(world, 0, rows)
    places = _geography(world).base.displacement.points(first.ravel(), second.ravel())
    tall = _pixel_m(world)[1]
    salts = step_rng(world.seed, MAJOR_STREAM).integers(0, 2**64, len(WANDER_PX), np.uint64)
    cost = np.ones(water.size)
    for (length, share), salt in zip(WANDER_PX.items(), salts, strict=True):
        cost += share * network._noise(places, length * tall, salt)
    cost = np.maximum(cost, LEAST_COST).reshape(water.shape)
    shut = (water == 1) | (water == 2)
    height = np.pad(pixels.astype(float), 1, mode="edge")
    around = np.pad(shut, 1)
    if _wraps(world):
        height[:, [0, -1]], around[:, [0, -1]] = height[:, [-2, 1]], around[:, [-2, 1]]
    steep = np.hypot(height[1:-1, 2:] - height[1:-1, :-2], height[2:, 1:-1] - height[:-2, 1:-1])
    steep[shut] = 0
    mean = steep.sum() / max((~shut).sum(), 1)
    cost += CLIMB_COST * np.minimum(steep / max(mean, 1.0), MAX_CLIMB)
    beside = np.zeros(shut.shape, dtype=bool)
    for y in range(3):
        for x in range(3):
            beside |= around[y : y + rows, x : x + columns]
    cost += RIVER_COST * (water == 3) + SHORE_COST * beside
    return np.where(shut, np.inf, cost)


def _pixel_m(world: WorldDefinition) -> tuple[NDArray[np.float64], float]:
    """The width of the pixels of each overview row and the height of all, in metres."""
    rows, columns = overview_shape(world)
    if world.geometry == "flat":
        return np.full(rows, world.width_m / columns), world.height_m / rows
    latitude = np.pi / 2 - np.pi * (np.arange(rows) + 0.5) / rows
    return 2 * np.pi * world.radius_m / columns * np.cos(latitude), np.pi * world.radius_m / rows


def _moves(world: WorldDefinition, cost: NDArray) -> list[tuple[NDArray, NDArray]]:
    """Per direction, the pixel each pixel leads to and the price; infinite where it leads out."""
    rows, columns = cost.shape
    wide, tall = _pixel_m(world)
    row, column = np.divmod(np.arange(cost.size), columns)

    def at(i: NDArray, j: NDArray) -> tuple[NDArray, NDArray]:
        inside = (j >= 0) & (j < rows)
        if not _wraps(world):
            inside &= (i >= 0) & (i < columns)
        to = np.where(inside, np.clip(j, 0, rows - 1) * columns + i % columns, 0)
        return to, np.where(inside, cost.ravel()[to], np.inf)

    found = []
    for i, j in _MOVES:
        to, there = at(column + i, row + j)
        mean = (cost.ravel() + there) / 2
        if max(abs(i), abs(j)) == 2:  # passes between two pixels: both must be open
            sides = [at(column + f(i / 2), row + f(j / 2))[1] for f in (math.floor, math.ceil)]
            mean = (mean * 2 + sides[0] + sides[1]) / 4
        across = i * (wide[row] + wide[to // columns]) / 2
        found.append((to, mean * np.hypot(across, j * tall)))
    return found


def _spread(moves: list, size: int, starts: list[int]) -> tuple[NDArray, NDArray, list[int]]:
    """Per pixel the price of the way from the nearest start, which one, and the pixel before."""
    best, label, before = [math.inf] * size, [-1] * size, [-1] * size
    for number, start in enumerate(starts):
        best[start], label[start] = 0.0, number
    queue = [(0.0, start) for start in starts]
    heapq.heapify(queue)
    ahead = [(memoryview(to), memoryview(price)) for to, price in moves]
    while queue:
        far, cell = heapq.heappop(queue)
        if far > best[cell]:
            continue
        own = label[cell]
        for to, price in ahead:
            total, other = far + price[cell], to[cell]
            if total < best[other]:
                best[other], label[other], before[other] = total, own, cell
                heapq.heappush(queue, (total, other))
    return np.array(best), np.array(label), before


def _links(moves: list, best: NDArray, label: NDArray) -> dict[tuple[int, int], tuple]:
    """The starts to be joined, each with the two pixels where their areas touch most cheaply.

    Two whose areas touch are not joined if a third is linked to both by shorter ways.
    """
    found = {}
    for to, price in moves:
        total = best + price + best[to]
        rows = np.flatnonzero((label != label[to]) & np.isfinite(total) & (label < label[to]))
        rows = rows[np.lexsort((rows, total[rows]))]
        pairs = label[rows] * (label.max() + 1) + label[to[rows]]
        for k in rows[np.unique(pairs, return_index=True)[1]].tolist():
            pair, way = (int(label[k]), int(label[to[k]])), (float(total[k]), k, int(to[k]))
            found[pair] = min(found.get(pair, way), way)
    near = {}
    for a, b in found:
        near.setdefault(a, set()).add(b)
        near.setdefault(b, set()).add(a)

    def far(a: int, b: int) -> float:
        return found[min(a, b), max(a, b)][0]

    return {
        (a, b): way
        for (a, b), way in sorted(found.items())
        if not any(max(far(a, c), far(b, c)) < way[0] for c in near[a] & near[b])
    }


def _smooth(line: NDArray, shut: NDArray) -> NDArray[np.float64]:
    """Points along a line of pixel positions as a curve that keeps its ends and stays dry."""
    gaps = np.hypot(*np.diff(line, axis=0).T)
    count = np.maximum(np.ceil(gaps * POINTS_PER_PX), 1).astype(int)
    first = np.repeat(np.arange(len(gaps)), count)
    share = (np.arange(len(first)) - np.repeat(np.cumsum(count) - count, count)) / count[first]
    points = line[first] + share[:, None] * (line[first + 1] - line[first])
    points = np.concatenate((points, line[-1:]))
    for _ in range(round(2 * (ROUND_PX * POINTS_PER_PX) ** 2)):
        middle = points[1:-1] + ((points[:-2] + points[2:]) / 2 - points[1:-1]) / 2
        column, row = np.floor(middle).astype(np.int64).T
        wet = shut[np.clip(row, 0, shut.shape[0] - 1), column % shut.shape[1]]
        points[1:-1] = np.where(wet[:, None], points[1:-1], middle)
    return points


def _unwrapped(world: WorldDefinition, line: NDArray) -> NDArray[np.float64]:
    """Pixel positions in a row that do not jump at the edge of a map that wraps."""
    if not _wraps(world):
        return line
    columns, steps = overview_shape(world)[1], np.diff(line, axis=0)
    steps[:, 0] -= np.rint(steps[:, 0] / columns) * columns
    return np.concatenate((line[:1], line[0] + np.cumsum(steps, axis=0)))


def _to_world(world: WorldDefinition, line: NDArray) -> NDArray[np.float64]:
    """Pixel positions as metres or longitude and latitude, rounded as they are stored."""
    rows, columns = overview_shape(world)
    x, y = line.T / [[columns], [rows]]
    if world.geometry == "sphere":
        found = np.round(np.stack((360 * x - 180, 90 - 180 * y), axis=1), 7)
        found[:, 0] = (found[:, 0] + 180) % 360 - 180
        return found
    found = np.round(np.stack((x * world.width_m, y * world.height_m), axis=1), 2)
    if world.boundary == "wrap_x":
        found[:, 0] %= world.width_m
    return found


def _to_pixels(world: WorldDefinition, points: NDArray) -> NDArray[np.float64]:
    """The inverse of `_to_world`, without jumps."""
    rows, columns = overview_shape(world)
    x, y = points.T
    if world.geometry == "sphere":
        x, y = (x + 180) / 360, (90 - y) / 180
    else:
        x, y = x / world.width_m, y / world.height_m
    return _unwrapped(world, np.stack((x * columns, y * rows), axis=1))


def major_lines(
    world: WorldDefinition,
    pixels: NDArray,
    water: NDArray,
    progress: Callable[[int, int], None] | None = None,
) -> list[MajorLine]:
    """The major roads, from the overview heights and its water raster (1 sea, 2 lake, 3 river)."""
    geo = _geography(world)
    network = Network(Sites(geo), lambda *_: False)
    cost = _pixel_cost(world, network, pixels, water)
    shut, (rows, columns) = np.isinf(cost), cost.shape
    tiles, starts, ends = [], [], []
    at = {}  # where lines start on a pixel, if not in its middle

    def middle(cell: int) -> tuple[float, float]:
        return at.get(cell, (cell % columns + 0.5, cell // columns + 0.5))

    majors = sorted(major_tiles(geo))
    for done, tile in enumerate(majors):
        if progress is not None:
            progress(done, len(majors))
        node = network.node(tile)
        if node is None:
            continue
        first, second = geo.base.displacement.positions(node.place[None])
        x, y = world_to_overview(world, float(first[0]), float(second[0]))
        i, j = np.meshgrid(*(np.arange(int(v) - START_PX, int(v) + START_PX + 1) for v in (x, y)))
        real = (j >= 0) & (j < rows) & (_wraps(world) | ((i >= 0) & (i < columns)))
        far = np.where(real, np.hypot(i + 0.5 - x, j + 0.5 - y), np.inf)
        far[real] = np.where(shut[j[real], i[real] % columns], np.inf, far[real])
        k = int(far.argmin())
        start = int(j.flat[k]) * columns + int(i.flat[k]) % columns
        if math.isfinite(far.flat[k]) and start not in starts:
            tiles.append(tile)
            starts.append(start)
            ends.append((x, y))
            if start == int(y) * columns + int(x):
                at[start] = x, y
    if progress is not None:
        progress(len(majors), len(majors))
    if len(tiles) < 2:
        return []
    moves = _moves(world, cost)
    best, label, before = _spread(moves, cost.size, starts)

    def back(cell: int) -> list[int]:
        way = [cell]
        while before[way[-1]] >= 0:
            way.append(before[way[-1]])
        return way

    ways = {pair: back(a)[::-1] + back(b) for pair, (_, a, b) in _links(moves, best, label).items()}
    beside = {}
    for way in ways.values():
        for a, b in zip(way, way[1:], strict=False):
            beside.setdefault(a, set()).add(b)
            beside.setdefault(b, set()).add(a)
    parts, lines = {}, []

    def part(way: list[int]) -> NDArray:
        """The curve between two forks, the same for every road that uses it."""
        turned = way[0] > way[-1]
        way = way[::-1] if turned else way
        if tuple(way) not in parts:
            line = np.array([middle(cell) for cell in way])
            parts[tuple(way)] = _smooth(_unwrapped(world, line), shut)
        return parts[tuple(way)][:: -1 if turned else 1]

    for (a, b), way in ways.items():
        forks = [k for k in range(1, len(way) - 1) if len(beside[way[k]]) != 2]
        cuts = [0, *forks, len(way) - 1]
        line = [part(way[k : m + 1])[:-1] for k, m in zip(cuts, cuts[1:], strict=False)]
        # From a town on a water pixel straight to the nearest dry one.
        line = line if way[0] in at else [np.array(ends[a])[None], *line]
        line += [np.array([middle(way[-1])]), *([] if way[-1] in at else [np.array([ends[b]])])]
        points = _to_world(world, _unwrapped(world, np.concatenate(line)))
        lines.append(MajorLine(tiles[a], tiles[b], points))
    return lines


def tiles_without_a_line(world: WorldDefinition, lines: list[MajorLine]) -> int:
    joined = {tile for line in lines for tile in (line.start, line.end)}
    return len(set(major_tiles(_geography(world))) - joined)


def followed(world: WorldDefinition, lines: list[MajorLine]) -> Major:
    """The town tiles that the lines lead through, for the roads of regions.

    A tile that a line only clips, or leaves and comes back from, is passed by.
    """
    geo = _geography(world)
    lattice, moved = geo.lattice, geo.base.displacement
    network = Network(Sites(geo), lambda *_: False)
    step = min(network.tile_m) / TILE_STEPS
    places, pairs, towns = {}, set(), {tile for line in lines for tile in (line.start, line.end)}
    for line in lines:
        points = moved.points(*line.points.T)
        delta = moved._wrapped(points[1:] - points[:-1])
        count = np.maximum(np.ceil(network._gap(points[:-1], points[1:]) / step), 1).astype(int)
        first = np.repeat(np.arange(len(delta)), count)
        share = (np.arange(len(first)) - np.repeat(np.cumsum(count) - count, count)) / count[first]
        dense = np.concatenate(
            (moved._step(points[first], share[:, None] * delta[first]), points[-1:])
        )
        tiles = lattice.tiles(dense)
        cuts = np.flatnonzero((np.diff(tiles, axis=0) != 0).any(axis=1)) + 1
        way = []  # of (tile, its points)
        for run in np.split(np.arange(len(dense)), cuts):
            tile = tuple(tiles[run[0]].tolist())
            seen = [k for k, (other, _) in enumerate(way) if other == tile]
            if seen:  # back again: what lay between is left out
                run = max(way[seen[0]][1], run, key=len)
                del way[seen[0] :]
            if len(way) > 1 and len(way[-1][1]) < CLIP_SHARE * TILE_STEPS:
                if tile in network.neighbours(way[-2][0]).values():
                    way.pop()
            way.append((tile, run))
        for (a, _), (b, _) in zip(way, way[1:], strict=False):
            pairs.add((min(a, b), max(a, b)))
        for tile, run in way:
            if tile not in towns:
                order = np.argsort(abs(np.arange(len(run)) - len(run) // 2), kind="stable")
                places.setdefault(tile, dense[run[order]])
    return Major(places, frozenset(pairs))


def overview_roads(
    world: WorldDefinition, lines: list[MajorLine], pixels: NDArray, water: NDArray
) -> tuple[list[dict], NDArray[np.uint8], NDArray[np.uint8]]:
    """The records and mask of the major roads on the overview, and a preview over its water."""
    shape, lattice = water.shape, _geography(world).lattice
    mask, records = np.zeros(shape, dtype=np.uint8), []
    preview = overview_water_preview(pixels, water)
    dry = (water != 1) & (water != 2)
    towns = []
    for line in lines:
        ends = [_tile_id(lattice, tile) for tile in (line.start, line.end)]
        points = np.round(_to_pixels(world, line.points), 2)
        towns += [points[0], points[-1]]
        row, column = _pixels_of(points, shape)
        shown = dry[row, column]
        mask[row[shown], column[shown]] = ROAD_LEGEND["major"]
        runs = np.split(np.arange(len(points)), np.flatnonzero(np.diff(shown)) + 1)
        records.append(
            {
                "id": "major:" + "/".join(ends),
                "class": "major",
                "from": ends[0],
                "to": ends[1],
                "lines": [points[run].tolist() for run in runs if shown[run[0]]],
            }
        )
    wide = mask > 0
    for axis in (0, 1):
        other = np.roll(mask > 0, 1, axis)
        if axis == 0 or not _wraps(world):
            other[(slice(None),) * axis + (0,)] = False
        wide |= other
    preview[wide & dry] = ROAD_COLOURS["major"]
    down, right = np.mgrid[-3:4, -3:4]
    for reach, colour in TOWN_MARKER:
        disc = np.hypot(down, right) <= reach
        for x, y in towns:
            row, column = _pixels_of(np.stack((x + right[disc], y + down[disc]), axis=1), shape)
            preview[row, column] = colour
    return records, mask, preview


def _pixels_of(points: NDArray, shape: tuple[int, int]) -> tuple[NDArray, NDArray]:
    column, row = np.floor(points).astype(np.int64).T
    return np.clip(row, 0, shape[0] - 1), column % shape[1]


def major_road_metadata(metadata: dict) -> dict:
    """Add the major roads and the constants behind them to the metadata of an overview."""
    omitted = [layer for layer in metadata["omitted_layers"] if layer != "roads"]
    return metadata | {
        "omitted_layers": omitted,
        "roads": {
            "layer": ROADS_LAYER,
            "records": ROAD_RECORDS_LAYER,
            "legend": {name: ROAD_LEGEND[name] for name in ("none", "major")},
            "mask": "uint8; the pixels a line passes through, except sea and lakes",
            "stream": MAJOR_STREAM,
            "cost": {
                "wander": [{"length_px": n, "share": share} for n, share in WANDER_PX.items()],
                "least": LEAST_COST,
                "climb": CLIMB_COST,
                "max_climb": MAX_CLIMB,
                "on_river": RIVER_COST,
                "beside_sea_or_lake": SHORE_COST,
            },
            "start_px": START_PX,
            "rounding_px": ROUND_PX,
            "points_per_px": POINTS_PER_PX,
        },
    }


def major_roads_record(world: WorldDefinition, lines: list[MajorLine]) -> dict:
    """What a project stores: every line in the world, not in pixels."""
    return {
        "format": "world-major-roads-v1",
        "world_id": world.world_id,
        "generator_version": world.generator_version,
        "settings": major_road_metadata({"omitted_layers": []})["roads"],
        "position_units": "metres" if world.geometry == "flat" else "degrees",
        "lines": [
            {"from": list(line.start), "to": list(line.end), "points": line.points.tolist()}
            for line in lines
        ],
    }


def stored_major_roads(world: WorldDefinition, document: dict) -> list[MajorLine]:
    """The lines of a stored record; fails if it belongs to another world or algorithm."""
    expected = major_roads_record(world, [])
    for name in ("format", "world_id", "generator_version", "settings"):
        if document.get(name) != expected[name]:
            raise ValueError(f"stored major roads do not match this world: {name} differs")
    return [
        MajorLine(tuple(row["from"]), tuple(row["to"]), np.array(row["points"]))
        for row in document["lines"]
    ]


def overview_road_document(
    world: WorldDefinition, shape: tuple[int, int], records: list[dict]
) -> dict:
    """The roads.json payload of the overview."""
    return {
        "format": "overview-roads-v1",
        "world_id": world.world_id,
        "seed": world.seed,
        "generator_version": world.generator_version,
        "rows": shape[0],
        "columns": shape[1],
        "roads": records,
    }
