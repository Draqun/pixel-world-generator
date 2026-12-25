"""Roads between the town tiles of a saved world, the same in every region; no I/O.

Neighbouring tiles of the settlement lattice are joined by the cheapest way over the ground between
them, searched on cells about 64 m wide. Those cells are bent by noise and the way is rounded, so no
road shows a grid. A road depends on the world and the tiles near it alone. Water finer than the
backbone is not looked at in that search: where the line meets it, `road_water` leads it on.
"""

import heapq
import math
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from itertools import combinations

import numpy as np
from numpy.typing import NDArray

from pixel_world.conditioning import _unit
from pixel_world.displacement import _FRAMES
from pixel_world.noise import value_noise
from pixel_world.region_water import _segments
from pixel_world.regional import Region, _positions
from pixel_world.road_water import (
    AROUND_M,
    LOOP,
    TWICE,
    WATER_RULES,
    Deck,
    RoadWater,
    _grown,
)
from pixel_world.seeds import step_rng
from pixel_world.settlements import (
    TOWN,
    VILLAGE,
    Settlement,
    Sites,
    _box_centre,
    _gap_m,
    _geography,
    _ground,
    _tile_id,
)
from pixel_world.world import WorldDefinition

ROADS_LAYER = "roads.png"
ROAD_RECORDS_LAYER = "roads.json"
ROADS_PREVIEW_LAYER = "roads-preview.png"
ROAD_LEGEND = {"none": 0, "lane": 1, "road": 2, "major": 3, "bridge": 4, "ford": 5}
MAJOR_WIDTH_M, ROAD_WIDTH_M, LANE_WIDTH_M = 7.0, 5.0, 3.0
ROAD_COLOURS = {
    "lane": (150, 92, 48),
    "road": (96, 52, 24),
    "major": (128, 16, 24),
    "bridge": (255, 236, 170),
    "ford": (120, 220, 230),
}

ROADS_STREAM = "roads.wander"
CELL_M = 64.0
APPROACH_SPLIT = 4  # cells of a way into a town, along the side of a cell
WANDER_M = {600.0: 0.9, 230.0: 0.45}  # noise lengths and their share of the cost
BEND_M = (1000.0, 300.0, 110.0)  # noise lengths that bend the cells
LEAST_COST = 0.2
SLOPE_DEG = 6.0  # this steep, a way costs twice as much as on the level
MAX_SLOPE_DEG = 30.0
RIVER_M, RIVER_COST = 24.0, 6.0  # beside backbone water
SHORE_COST = 2.0  # in cells next to one that no road can use
DETOUR_M = 2000.0  # how far a way may go beyond its two nodes, along the sides of a tile
MAJOR_DETOUR_M = 6000.0  # of a major road, which must get through
DRY_STEP_M = 128.0
NODE_CELLS = 6  # how far a node may move to dry ground
TOWN_REACH_M = 768.0  # from the node; nearer, a road heads for the town itself
NODE_REACH_M = 1024.0  # what depends on the town or the other roads of a node lies this near
AHEAD_CELLS = 8  # how far a road is followed into the next one, before the rounding
SAME_SIDE = 0.5  # cosine; roads that all come from one side of a node just end there
TIP_CELLS = 5  # left out on both sides of a turn over 90 degrees where two ways are joined
SHARED_COST = 0.5  # of the cost, near a node on the ways of earlier roads
BESIDE_M = 15.0  # a lane that runs this near to a road or an earlier lane becomes one with it
BLEND = 8  # points in which it does so
STEP_M = 8.0
ROUND_M = 64.0  # standard deviation of the rounding along a road
ROAD_REACH_M = 800.0  # from a node or tile, how far what happens there can show
SAMPLE = 16  # every so many pixels are asked what the region is near
SPARSE_CELLS = 8  # and which cells may be near it

_OFFSETS = [(i, j) for i in (-1, 0, 1) for j in (-1, 0, 1) if (i, j) != (0, 0)]
_MOVES = [(i, j) for i in range(-2, 3) for j in range(-2, 3) if math.gcd(i, j) == 1]
_REACH = 3 * round(ROUND_M / STEP_M)
_KERNEL = np.exp(-0.5 * (np.arange(-_REACH, _REACH + 1) * STEP_M / ROUND_M) ** 2)
_KERNEL /= _KERNEL.sum()

Tile = tuple[int, int, int]


def check_region_roads(settlements: bool, roads: bool) -> None:
    """Reject an unsupported request before any generation or write."""
    if roads and not settlements:
        raise ValueError("roads join towns: add --settlements to --roads")


@dataclass(frozen=True)
class _Node:
    """Where the roads of a tile meet: its cell in the tile, unbent, and its real place."""

    cell: tuple[int, int]
    point: NDArray[np.float64]
    place: NDArray[np.float64]


@dataclass(frozen=True)
class _Road:
    """The lines of a road, its bridges and fords, and the places where it has no way."""

    lines: list[NDArray[np.float64]]
    decks: list[Deck]
    gaps: list[NDArray[np.float64]]
    before: NDArray[np.float64]  # the line without a look at fine water
    led: list[tuple[int, int]]  # which points of that were drawn anew


@dataclass(frozen=True)
class Major:
    """Where the major roads of the overview lead: what the roads of a region follow."""

    places: dict[Tile, NDArray[np.float64]]  # per tile without a major town, the line, middle first
    pairs: frozenset[tuple[Tile, Tile]]  # tiles in a row on a line, lower address first


def _search(
    cost: NDArray, start: int, goals: set[int], jumps: dict[int, list] | None = None
) -> list[int]:
    """The cells of the cheapest way from the goal it reaches first back to start; [] if none.

    `jumps` holds for some cells others that can be reached from there, and at what price.
    """
    padded = np.pad(cost, 2, constant_values=np.inf)
    width = padded.shape[1]
    flat = padded.ravel()

    def inner(cell: int) -> int:
        return (cell // cost.shape[1] + 2) * width + cell % cost.shape[1] + 2

    moves = []
    for i, j in _MOVES:
        step = j * width + i
        between = flat + np.roll(flat, -step)
        if max(abs(i), abs(j)) == 2:  # passes between two cells: both must be open
            a, b = (np.roll(flat, -(f(j / 2) * width + f(i / 2))) for f in (math.floor, math.ceil))
            between = (between + a + b) / 2
        moves.append((step, (math.hypot(i, j) / 2 * between).tolist()))
    jumps = {
        inner(cell): [(inner(to), price) for to, price in found]
        for cell, found in (jumps or {}).items()
    }
    best, before = [math.inf] * len(flat), [-1] * len(flat)
    start, goals = inner(start), {inner(goal) for goal in goals}
    best[start] = 0.0
    queue = [(0.0, start)]
    while queue:
        far, cell = heapq.heappop(queue)
        if far > best[cell]:
            continue
        if cell in goals:
            way = [cell]
            while before[way[-1]] >= 0:
                way.append(before[way[-1]])
            return [(c // width - 2) * cost.shape[1] + c % width - 2 for c in way]
        onward = [(cell + step, price[cell]) for step, price in moves]
        for to, price in onward + jumps.get(cell, []):
            total = far + price
            if total < best[to]:
                best[to], before[to] = total, cell
                heapq.heappush(queue, (total, to))
    return []


def _joined(way: list[int], earlier: dict[int, list[int]]) -> list[int]:
    """A way from its goal back to its start; one that meets an earlier way goes on as that does.

    `earlier` holds for each cell of the ways so far the rest of the way from there.
    """
    way = earlier.get(way[0], []) + way if way else way
    for k, cell in enumerate(way):
        earlier.setdefault(cell, way[:k])
    return way


class Network:
    """The roads of a world, each found when first asked for.

    `near` tells whether a real place lies within some metres of the region: only there are towns,
    the meetings of roads and fine water worked out. `around` holds places whose box spans most of
    that water.
    """

    def __init__(
        self,
        sites: Sites,
        near: Callable,
        around: NDArray | None = None,
        major: Major | None = None,
    ) -> None:
        self._major = major or Major({}, frozenset())
        self._sites, self._geo, self._near = sites, sites.geography, near
        self._base, self._lattice = self._geo.base, self._geo.lattice
        world = self._world = self._base.world
        self._sphere = world.geometry == "sphere"
        if self._sphere:
            tile = (world.radius_m * math.pi / 2 / self._lattice.columns,) * 2
        else:
            tile = world.width_m / self._lattice.columns, world.height_m / self._lattice.rows
        self.tile_m = tile
        self._split = tuple(max(2, round(side / CELL_M)) for side in tile)
        self._cell_m = tuple(side / n for side, n in zip(tile, self._split, strict=True))
        salts = step_rng(world.seed, ROADS_STREAM).integers(0, 2**64, 5, np.uint64)
        self._bends = list(zip(BEND_M, salts[:3], strict=True))
        self._wander = list(zip(WANDER_M.items(), salts[3:], strict=True))
        self._nodes, self._dry, self._joined = {}, {}, {}
        self._boxes, self._routes, self._met, self._roads = {}, {}, {}, {}
        self._water = RoadWater(sites, around, _search, self._wandering, salts[2])

    # Places

    def _gap(self, points: NDArray, other: NDArray) -> NDArray:
        return _gap_m(self._base, points, other)

    def _bent(self, points: NDArray) -> NDArray[np.float64]:
        """Real places of unbent points."""
        for length, salt in self._bends:
            points = self._base.displacement._octave(points, length, salt)
        return points

    def _beyond(self, face: int, u: NDArray, v: NDArray) -> tuple[NDArray, NDArray]:
        """Unbent points at u, v tiles of a face or past its edges, and whether there is a place.

        Past the edge of a cube face its tiles go on as those of the next face, which they match.
        There is nothing past the corner of a face or the edge of a bounded world.
        """
        lattice = self._lattice
        out_u, out_v = (u < 0) | (u > lattice.columns), (v < 0) | (v > lattice.rows)
        if not self._sphere:
            if self._world.boundary == "wrap_x":
                out_u = np.zeros_like(out_u)
            return lattice.points(0, u, v), ~out_u & ~out_v
        normal, right, down = _FRAMES[face]
        across, along = ((2 * t / lattice.columns - 1) * math.pi / 4 for t in (u, v))
        a, b = np.tan(across)[:, None], np.tan(along)[:, None]
        points = normal + a * right + b * down
        for out, angle, side, rest in (
            (out_u, across, right, b * down),
            (out_v, along, down, a * right),
        ):
            back = 1 / np.tan(abs(angle[out]))[:, None]
            points[out] = np.sign(angle[out])[:, None] * side + back * normal + rest[out]
        return _unit(points), ~(out_u & out_v)

    def neighbours(self, tile: Tile) -> dict[tuple[int, int], Tile]:
        """The tiles around one, by the step to each."""
        steps = np.array(_OFFSETS)
        points, real = self._beyond(tile[0], *(steps + 0.5 + tile[1:]).T)
        if not self._sphere:
            points[:, 0] %= self._world.width_m
        found = self._lattice.tiles(points)
        return {
            step: tuple(own.tolist())
            for step, own, ok in zip(_OFFSETS, found, real, strict=True)
            if ok and tuple(own.tolist()) != tile
        }

    def _cells(self, tile: Tile, columns: range, rows: range, split: int = 1) -> tuple:
        """Unbent centres of cells counted from the corner of a tile, and whether they exist."""
        i, j = (v.ravel() for v in np.meshgrid(columns, rows))
        u, v = ((k + 0.5) / (split * n) for k, n in zip((i, j), self._split, strict=True))
        return self._beyond(tile[0], tile[1] + u, tile[2] + v)

    def _grid(self, tile: Tile, columns: range, rows: range, split: int = 1) -> tuple:
        """Unbent points, real places and costs of cells."""
        points, real = self._cells(tile, columns, rows, split)
        places = self._bent(points)
        shape = len(rows), len(columns)
        height, land, carrier = _ground(self._geo, places)
        fresh = self._geo.fresh
        rise = np.gradient(height.reshape(shape), *(m / split for m in self._cell_m[::-1]))
        slope = np.degrees(np.arctan(np.hypot(*rise)))
        cost = self._wandering(places).reshape(shape) + (slope / SLOPE_DEG) ** 2
        cost += RIVER_COST * (
            fresh.distance_m(carrier) <= max(RIVER_M, 0.75 * CELL_M / split)
        ).reshape(shape)
        shut = ~(land & real & ~fresh._lakes.contain(carrier)).reshape(shape)
        shut |= slope > MAX_SLOPE_DEG
        around = np.pad(shut, 1)
        beside = np.zeros(shape, dtype=bool)
        for x, y in _OFFSETS:
            beside |= around[1 + y : 1 + y + shape[0], 1 + x : 1 + x + shape[1]]
        return points, places, np.where(shut, np.inf, cost + SHORE_COST * beside)

    def _wandering(self, places: NDArray) -> NDArray:
        """What a metre costs on level ground."""
        shares = [s * self._noise(places, length, salt) for (length, s), salt in self._wander]
        return np.maximum(1 + sum(shares), LEAST_COST)

    def _noise(self, points: NDArray, length: float, salt: np.uint64) -> NDArray:
        period = None
        if self._sphere:
            coordinates = tuple(points.T * (self._world.radius_m / length))
        else:
            x, y = points.T
            coordinates = x / length, y / length
            if self._world.boundary == "wrap_x":
                period = max(2, round(self._world.width_m / length))
                coordinates = x / self._world.width_m * period, y / length
        return value_noise(coordinates, salt, period)

    # The mesh

    def node(self, tile: Tile) -> _Node | None:
        """The middle of the box a town of this tile lies in, moved off water; None without land.

        In a tile that a major road leads through far from there, a place on that road.
        """
        if tile not in self._nodes:
            self._nodes[tile] = self._find_node(tile)
        return self._nodes[tile]

    def _find_node(self, tile: Tile) -> _Node | None:
        for kind in (TOWN, replace(TOWN, unsettled_biomes=())):  # roads also cross deserts
            centre = _box_centre(self._geo, kind, tile, True)
            if centre is not None:
                break
        line = self._major.places.get(tile)
        # A town this near to the line has the major road lead through it.
        if line is not None and (centre is None or self._gap(line, centre).min() > NODE_REACH_M):
            spare = None
            for place in line:
                node, clear = self._open_cell(tile, place)
                if clear:
                    return node
                spare = spare or node
            if spare is not None:
                return spare
        return None if centre is None else self._open_cell(tile, centre)[0]

    def _open_cell(self, tile: Tile, centre: NDArray) -> tuple[_Node | None, bool]:
        """The cell nearest to a place that a road can use, and whether it is off the rivers."""
        _, u, v = self._lattice.locate(centre[None])
        ranges = []
        for t, own, n in zip((u, v), tile[1:], self._split, strict=True):
            at = int((t[0] - own) * n)
            ranges.append(range(max(at - NODE_CELLS, 0), min(at + NODE_CELLS + 1, n)))
        points, places, cost = self._grid(tile, *ranges)
        cost = cost.ravel()
        # Off the river if there is such a cell: centres are often chosen on one.
        far = self._gap(places, centre) + np.where(cost < RIVER_COST, 0, 1e6)
        best = int(np.where(np.isfinite(cost), far, np.inf).argmin())
        if not math.isfinite(cost[best]):
            return None, False
        row, column = divmod(best, len(ranges[0]))
        node = _Node((ranges[0][column], ranges[1][row]), points[best], places[best])
        return node, bool(cost[best] < RIVER_COST)

    def _aside(self, tile: Tile) -> bool:
        """Whether a town of this tile would lie too far from its node, which a major road moved."""
        if tile not in self._major.places:
            return False
        centre, node = self._sites.box_centre(TOWN, tile), self.node(tile)
        if centre is None or node is None:
            return False
        return bool(self._gap(node.place[None], centre)[0] > NODE_CELLS * CELL_M)

    def _town(self, tile: Tile) -> Settlement | None:
        """The town that the roads of a tile lead to."""
        return None if self._aside(tile) else self._sites.at(TOWN, tile)

    def _dry_line(self, a: NDArray, b: NDArray) -> bool:
        step = self._base.displacement._wrapped((b - a)[None])
        count = max(2, math.ceil(self._gap(a[None], b)[0] / DRY_STEP_M))
        points = a + np.linspace(0, 1, count)[:, None] * step
        if self._sphere:
            points = _unit(points)
        _, land, carrier = _ground(self._geo, points)
        return bool((land & ~self._geo.fresh._lakes.contain(carrier)).all())

    def joined(self, a: Tile, b: Tile) -> bool:
        """Whether two neighbours are joined: no third tile next to both lies between them.

        Tiles in a row on a major road always are.
        """
        a, b = sorted((a, b))
        if (a, b) not in self._joined:
            self._joined[a, b] = self._join(a, b)
        return self._joined[a, b]

    def _join(self, a: Tile, b: Tile) -> bool:
        ends = [self.node(a), self.node(b)]
        if None in ends:
            return False
        if (a, b) in self._major.pairs:
            return True
        one, two = (end.place for end in ends)
        gap = self._gap(one[None], two)[0]
        for tile in set(self.neighbours(a).values()) & set(self.neighbours(b).values()):
            other = self.node(tile)
            if (
                other is not None
                and self._gap(np.stack((one, two)), other.place).max() < gap
                and self._dry_line(one, other.place)
                and self._dry_line(two, other.place)
            ):
                return False
        return True

    def pairs(self, tile: Tile) -> list[tuple[Tile, Tile]]:
        """The joined pairs of neighbours, lower address first, whose roads can enter a tile."""
        found = set()
        for a in {tile, *self.neighbours(tile).values()}:
            for step, b in self.neighbours(a).items():
                if a < b and tile in self._between(a, step) and self.joined(a, b):
                    found.add((a, b))
        return sorted(found)

    def _between(self, tile: Tile, step: tuple[int, int]) -> set[Tile]:
        """The two or four tiles a way from a tile to its neighbour does not leave."""
        around = self.neighbours(tile) | {(0, 0): tile}
        return {around[i, j] for i in {0, step[0]} for j in {0, step[1]} if (i, j) in around}

    def route(self, a: Tile, b: Tile) -> NDArray[np.float64] | None:
        """Unbent points of the cheapest way between two nodes, or None: no way."""
        if (a, b) not in self._routes:
            self._routes[a, b] = self._find_route(a, b)
        return self._routes[a, b]

    def _find_route(self, a: Tile, b: Tile) -> NDArray[np.float64] | None:
        points, _, cost = self._grid(a, *self._box(a, b))
        first, last = (int(self._gap(points, self.node(tile).point).argmin()) for tile in (a, b))
        way = _search(cost, first, {last})
        return points[way[::-1]] if way else None

    def _box(self, a: Tile, b: Tile) -> tuple[range, range]:
        """The columns and rows of cells, counted from a, in which the way to b is searched."""
        if (a, b) not in self._boxes:
            start, end = self.node(a), self.node(b)
            # On a narrow wrapped world the same neighbour lies on both sides: take the nearer.
            steps = [step for step, tile in self.neighbours(a).items() if tile == b]
            across = (end.cell[0] - start.cell[0]) / self._split[0]
            step = min(steps, key=lambda s: abs(s[0] + across))
            tiles = [
                range(min(s, 0) * n, (max(s, 0) + 1) * n)
                for s, n in zip(step, self._split, strict=True)
            ]
            points, _ = self._cells(a, *tiles)
            nodes = [
                divmod(int(self._gap(points, node.point).argmin()), len(tiles[0]))[::-1]
                for node in (start, end)
            ]
            more = MAJOR_DETOUR_M if (a, b) in self._major.pairs else DETOUR_M
            self._boxes[a, b] = tuple(
                own[max(min(at) - round(more / m), 0) : max(at) + round(more / m) + 1]
                for own, at, m in zip(tiles, zip(*nodes, strict=True), self._cell_m, strict=True)
            )
        return self._boxes[a, b]

    def may_show(self, a: Tile, b: Tile) -> bool:
        """Whether the region is near enough to a node or to where the way is searched."""
        if any(self._near(self.node(tile).place, NODE_REACH_M + ROAD_REACH_M) for tile in (a, b)):
            return True
        some = (own[::SPARSE_CELLS] for own in self._box(a, b))
        places = self._bent(self._cells(a, *some)[0])
        return self._shows(places, (0, len(places) - 1), 2 * SPARSE_CELLS * CELL_M)

    def _paths(self, tile: Tile) -> dict[tuple[Tile, Tile], NDArray]:
        """The ways of all roads of a tile, ending there."""
        found = {}
        for other in set(self.neighbours(tile).values()):
            pair = min(tile, other), max(tile, other)
            if self.joined(*pair) and (path := self.route(*pair)) is not None:
                found[pair] = path if pair[1] == tile else path[::-1]
        return dict(sorted(found.items()))

    # The drawn line

    def _continuous(self, points: NDArray) -> NDArray:
        """Points in a row that do not jump at a wrap join."""
        if self._world.boundary != "wrap_x":
            return points
        steps = self._base.displacement._wrapped(np.diff(points, axis=0))
        return np.concatenate((points[:1], points[0] + np.cumsum(steps, axis=0)))

    def _dense(self, path: NDArray) -> NDArray:
        """Points about STEP_M apart, the same on every road that follows the same cells."""
        path = self._continuous(path)
        gaps = self._gap(path[:-1], path[1:])
        pieces = [
            a + (b - a) * (np.arange(count) / count)[:, None]
            for a, b, count in zip(
                path, path[1:], np.maximum(np.rint(gaps / STEP_M), 1), strict=False
            )
        ]
        return np.concatenate((*pieces, path[-1:]))

    def _ends(self, tile: Tile) -> dict[tuple[Tile, Tile], tuple[NDArray, bool]]:
        """How each road of a tile really ends there, and whether it runs on into another one.

        All head for the town. Without one the two that lie most straight ahead of each other are
        led past the node as one road and the others join it, so that none turns sharply on open
        land; if major roads meet there, two of those. Each uses the ways found before it where it
        can.
        """
        if tile in self._met:
            return self._met[tile]
        node, paths = self.node(tile), self._paths(tile)
        town = self._town(tile)
        self._met[tile] = met = {pair: (path, False) for pair, path in paths.items()}
        if town is None and len(paths) < 2:
            return met
        split = 1 if town is None else APPROACH_SPLIT
        ranges = []
        for at, cell_m in zip(node.cell, self._cell_m, strict=True):
            reach = math.ceil(NODE_REACH_M / cell_m * split)
            ranges.append(range(split * at - reach, split * (at + 1) + reach))
        points, places, cost = self._grid(tile, *ranges, split)
        cost[(self._gap(places, node.place) > NODE_REACH_M).reshape(cost.shape)] = np.inf

        cuts, cells = {}, {}  # where each way comes near the node for good, in its last half
        for pair, path in paths.items():
            far = self._gap(self._bent(path), node.place)
            last = np.flatnonzero(far > TOWN_REACH_M)[-1:]
            cuts[pair] = max(int(last.sum()) + 1, (len(path) + 1) // 2)
            cells[pair] = int(self._gap(points, path[cuts[pair]]).argmin())
        order, into = list(paths), {}
        if town is not None:
            goals = dict.fromkeys(paths, int(self._gap(places, town.point).argmin()))
        else:
            sides = np.stack([path[cuts[pair]] for pair, path in paths.items()]) - node.point
            sides = dict(zip(paths, _unit(self._base.displacement._wrapped(sides)), strict=True))

            def turn(two: tuple) -> float:
                return float(sides[two[0]] @ sides[two[1]])

            major = [pair for pair in paths if pair in self._major.pairs]
            main = min(combinations(major if len(major) > 1 else paths, 2), key=turn)
            if turn(main) > SAME_SIDE:
                return met
            order.sort(key=lambda pair: pair not in main)
            for pair in paths:
                ahead = [(other, pair) for other in main if other != pair]
                into[pair] = min(ahead, key=turn)[0]
            goals = {pair: cells[other] for pair, other in into.items()}

        used = np.zeros(cost.size, dtype=bool)
        for pair in order:
            path, cut = paths[pair], cuts[pair]
            share = np.where(used, SHARED_COST, 1).reshape(cost.shape)
            way = _search(cost * share, goals[pair], {cells[pair]})
            if len(way) < 2:
                continue  # no way, or both roads come the same way: it ends at the node
            used[way] = True
            met[pair] = self._joint(path[: cut + 1], points[way]), False
            if town is None:
                other, at = paths[into[pair]], cuts[into[pair]]
                ahead = other[max(at - AHEAD_CELLS, 0) : at + 1][::-1]
                met[pair] = self._joint(met[pair][0], ahead), True
        return met

    def _joint(self, one: NDArray, two: NDArray) -> NDArray:
        """Two ways as one, the second from where the first ends; a sharp tip is left out."""
        n = TIP_CELLS
        if min(len(one), len(two)) > n:
            steps = np.stack((one[-1] - one[-1 - n], two[n] - two[0]))
            if np.prod(self._base.displacement._wrapped(steps), axis=0).sum() < 0:
                return np.concatenate((one[:-n], two[n:]))
        return np.concatenate((one[:-1], two))

    def line(self, a: Tile, b: Tile, right: set[Tile]) -> NDArray[np.float64] | None:
        """Real points of a road about STEP_M apart, rough near nodes that are not in `right`."""
        both = self._lines(a, b, right)
        return None if both is None else both[1]

    def _lines(self, a: Tile, b: Tile, right: set[Tile]) -> tuple[NDArray, NDArray] | None:
        """The points of a road before the bending and in the world."""
        path = self.route(a, b)
        if path is None:
            return None
        (start, off), (end, on) = (
            self._ends(tile)[a, b] if tile in right else (way, False)
            for tile, way in ((a, path[::-1]), (b, path))
        )
        middle = len(path) // 2  # both ends leave it as it is
        line = self._dense(np.concatenate((start[len(path) - middle :][::-1], end[middle:])))
        plain, line = self._rounded(line, off, on)
        for tile, more in ((a, off), (b, on)):
            plain, line = plain[::-1], line[::-1]
            place, stop = self.node(tile).place, len(line)
            if more:  # past the node it is the other road's line, which it has long joined
                inside = np.flatnonzero(self._gap(line, place) < NODE_REACH_M - CELL_M)
                stop = inside[-1] + 1 if inside.size else stop
            elif tile in right and (town := self._town(tile)):
                inside = np.flatnonzero(self._gap(line, town.point) < TOWN.radius_m)
                stop = inside[0] + 1 if inside.size else stop
            plain, line = plain[:stop], line[:stop]
        return plain, line

    def _rounded(self, line: NDArray, off: bool, on: bool) -> tuple[NDArray, NDArray]:
        """A dense line rounded, before the bending and in the world.

        An end that does not run `off` or `on` into another road stays where it is.
        """
        for more in (on, off):  # turned round twice
            if not more:
                line = np.concatenate((line, 2 * line[-1] - line[-_REACH - 1 : -1][::-1]))
            line = line[::-1]
        line = np.stack([np.convolve(axis, _KERNEL, mode="valid") for axis in line.T], axis=1)
        line = _unit(line) if self._sphere else line
        return line, self._bent(line)

    # Over fine water

    def road(self, a: Tile, b: Tile) -> _Road | None:
        """A road over its rivers and round its lakes; as it is in the world near the region."""
        if (a, b) not in self._roads:
            self._roads[a, b] = self._find_road(a, b)
        return self._roads[a, b]

    def _find_road(self, a: Tile, b: Tile) -> _Road | None:
        ends = {tile: self.node(tile).place for tile in (a, b)}
        right = {t for t, place in ends.items() if self._near(place, NODE_REACH_M + 2 * AROUND_M)}
        while True:
            line = self.line(a, b, right)
            seen = None if line is None else self._wet(line)
            if seen is None:
                return None
            (first, stop), wet = seen
            shown = line[max(first - 2 * LOOP, 0) : stop + 2 * LOOP]  # a loop can reach so far
            rough = {t for t in ends if self._gap(shown, ends[t]).min() < NODE_REACH_M}
            if rough <= right:
                return self._over(line, wet)
            right |= rough

    def _wet(self, line: NDArray) -> tuple[tuple[int, int], list[tuple[int, int]]] | None:
        """The part of a line that the region needs and where it touches water; None: not near."""
        # What cannot show here even if all of it were wet needs no look at the water: a stretch
        # that does ends after `a` and begins before `b`, whatever its length.
        last = len(line) - 1
        if not self._shows(line, (0, last)):
            return None
        steps = range(0, last + SPARSE_CELLS, SPARSE_CELLS)
        a = bisect_left(steps, True, key=lambda k: self._shows(line, (0, min(k, last))))
        b = bisect_left(steps, True, key=lambda k: self._shows(line, (max(last - k, 0), last)))
        a, b = steps[a], last - steps[b]
        half = max((b - a) // 2 + SPARSE_CELLS, TWICE)  # so that some of its wet points are there
        first, stop = max((a + b) // 2 - half, 0), min((a + b) // 2 + half, last)
        while True:  # until the first and the last wet stretch lie wholly in it
            wet = self._water.stretches(line[first : stop + 1])
            early = first > 0 and wet and wet[0][0] <= TWICE
            late = stop < last and wet and wet[-1][1] >= stop - first - TWICE
            if not early and not late:
                return (first, stop + 1), [(i + first, j + first) for i, j in wet]
            first = max(first - 2 * TWICE, 0) if early else first
            stop = min(stop + 2 * TWICE, last) if late else stop

    def _shows(self, line: NDArray, wet: tuple[int, int], more: float = 0.0) -> bool:
        """Whether a wet stretch in a part of a line may be led where the region is."""
        places, reach = self._water.around(line, wet, parts=True)
        return any(self._near(place, reach + more) for place in places)

    def _over(self, line: NDArray, wet: list[tuple[int, int]]) -> _Road:
        """A line led round or over the water it touches near the region."""
        around = {stretch: self._water.around(line, stretch) for stretch in wet}
        near = [k for k in wet if any(self._near(place, around[k][1]) for place in around[k][0])]
        led = {stretch: self._water.led(line, stretch) for stretch in near}
        for stretch in near:  # a loop with the next one is cut below: that must be led as well
            if led[stretch] is None:
                continue
            _, new, _, named = led[stretch]
            at = wet.index(stretch)
            for beside in (*named, *wet[max(at - 1, 0) : at + 2]):
                if beside not in led:
                    places, reach = self._water.around(line, beside)
                    if any(self._gap(new, place).min() <= reach for place in places):
                        led[beside] = self._water.led(line, beside)
        parts, decks, gaps, anew, rest, rows = [], [], [], [], line, np.arange(len(line))
        for start, stop in sorted(led, reverse=True):
            if led[start, stop] is None:
                gaps.append(line[(start + stop) // 2])
                parts.append((rest[stop:], rows[stop:]))
                rest, rows = rest[: start + 1], rows[: start + 1]
            else:
                old, new, over, _ = led[start, stop]
                rest = np.concatenate((rest[: old.start], new, rest[old.stop :]))
                rows = np.concatenate((rows[: old.start], np.full(len(new), -1), rows[old.stop :]))
                decks += over
                anew.append((old.start, old.stop - 1))
        parts.append((rest, rows))
        lines = []
        for part, rows in parts[::-1]:
            if len(part) < 2:
                continue
            whole, left, decks = self._water.unlooped(part, rows, decks)
            lines.append(whole)
            if len(lost := np.setdiff1d(rows, left)):
                a, b = lost[0], lost[-1]
                both = [(x, y) for x, y in anew if x <= b + 1 and y >= a - 1]
                span = int(min(a, *(x for x, _ in both))), int(max(b, *(y for _, y in both)))
                anew = sorted({*anew, span} - ({*both} - {span}), reverse=True)
        return _Road(lines, decks[::-1], gaps[::-1], line, anew)

    # Lanes

    def lanes(self, tile: Tile) -> dict[Tile | None, _Road]:
        """The lanes of a town tile that can show near the region, by the tile of their village.

        Under None the road from a town that a major road passes by, led like a lane before all
        others.

        Each is the cheapest way inside the tile to its nearest road or, if there is none, to the
        node; near a town, to its edge. They are led there one after the other, the nearest to the
        node first, and where one meets an earlier lane it goes on as that does. All are led as if
        every village tile that tries had a village: whether it has costs a look at fine water,
        which only lanes near the region need.
        """
        split, sites, node = VILLAGE.split, self._sites, self.node(tile)
        homes = [
            (tile[0], split * tile[1] + i, split * tile[2] + j)
            for i in range(split)
            for j in range(split)
        ]
        centres = {home: sites.box_centre(VILLAGE, home) for home in homes}
        centres = {home: centre for home, centre in centres.items() if centre is not None}
        if self._aside(tile):
            centres[None] = sites.box_centre(TOWN, tile)
        if node is None or not centres:
            return {}
        ends = self._road_cells(tile, set())
        columns, rows = self._split
        points, places, cost = self._grid(tile, range(columns), range(rows))
        if not ends:
            ends = {node.cell[1] * columns + node.cell[0]: None}
        open_ = np.isfinite(cost).ravel()
        # Nearer to the node the roads depend on the town, which costs a look at fine water too.
        far = self._gap(places, node.place)
        zone = far <= NODE_REACH_M + 4 * CELL_M
        close = np.isfinite(cost) & (far <= NODE_REACH_M + 6 * CELL_M).reshape(cost.shape)
        dry = np.zeros(cost.size, dtype=bool)
        dry[list(ends)] = True
        dry = dry.reshape(cost.shape) & close
        while (more := _grown(dry) & close).sum() > dry.sum():
            dry = more
        zone &= dry.ravel()  # from elsewhere there is no way on to the roads or the town
        # A village can lie this far from the middle of its box.
        spare = (TOWN if None in centres else VILLAGE).box_m / math.sqrt(2)
        zone_near = self._near(node.place, NODE_REACH_M + 6 * CELL_M + ROAD_REACH_M + spare)
        town = self._town(tile) if zone_near else None
        real = {}
        if zone_near:
            real = self._road_cells(tile, {tile}) or {cell: None for cell in ends}
            if town is not None:
                inner = self._gap(places, town.point) <= TOWN.radius_m
                real = dict.fromkeys(np.flatnonzero(inner).tolist()) | real
        found, rough, led = {}, {}, {}

        def rank(home: Tile | None) -> tuple:
            return home is not None, self._gap(centres[home][None], node.place)[0], home

        for home in sorted(centres, key=rank):
            aside = self._gap(places, centres[home])
            start = int(np.where(open_, aside, np.inf).argmin())
            goals = {*ends, *np.flatnonzero(zone).tolist()}
            way = _joined(_search(cost, start, goals | set(rough)), rough)
            if not way:
                continue
            end, fixed = ends.get(way[0]), set(way)
            if zone[way[0]] and zone_near:  # on to the town or the roads as they really are
                last = _search(np.where(close, cost, np.inf), way[0], set(real) | set(led))
                if last := _joined(last, led):
                    way, end = last + way[1:], real[last[0]]
                    fixed = fixed if len(fixed) > 1 else set(way)
            # The village is somewhere in this square, and its lane joins this way not far off.
            course = np.concatenate((self._water.square(centres[home], spare), places[way]))
            if not self._shows(course, (0, len(course) - 1), 2 * CELL_M) and not any(
                self._near(places[cell], AROUND_M + 160.0 + 2 * CELL_M + spare)
                for cell in way
                if aside[cell] < 440 + spare
            ):
                continue
            site = sites.at(TOWN, tile) if home is None else sites.at(VILLAGE, home)
            if site is None:
                continue
            start = int(np.where(open_, self._gap(places, site.point), np.inf).argmin())
            # A road that the village reaches before its way will do.
            roads = {cell: to for cell, to in ends.items() if not zone[cell]}
            roads |= real if zone[start] else {}
            first = _search(cost, start, fixed | set(roads))
            if first:
                if first[0] in roads:
                    way, end = first[:1], roads[first[0]]
                path = points[[*first[::-1], *way[: way.index(first[0])][::-1]]]
                lane = self._lane(path, site, end, town)
                for earlier in list(found.values()):
                    lane = lane and self._merged(lane, earlier)
                if lane is not None:
                    found[home] = lane
        return found

    def _road_cells(self, tile: Tile, right: set[Tile]) -> dict[int, tuple]:
        """The cells of a tile that hold a road, with the road and which point of it; see `line`."""
        columns, rows = self._split
        found = {}
        for pair in self.pairs(tile):
            both = self._lines(*pair, right & set(pair))
            if both is None:
                continue
            points = both[0].copy()
            if self._world.boundary == "wrap_x":
                points[:, 0] %= self._world.width_m
            face, u, v = self._lattice.locate(points)
            column = np.floor((u - tile[1]) * columns).astype(int)
            row = np.floor((v - tile[2]) * rows).astype(int)
            own = (face == tile[0]) & (column >= 0) & (column < columns) & (row >= 0) & (row < rows)
            for k in np.flatnonzero(own).tolist():
                found.setdefault(int(row[k]) * columns + int(column[k]), (pair, *both, k))
        return found

    def _lane(
        self, path: NDArray, site: Settlement, end: tuple | None, town: Settlement | None
    ) -> _Road | None:
        """A lane from the edge of a village along unbent points, into a road or to the town."""
        if end is None:
            line = self._rounded(self._dense(path), False, False)[1]
            return self._led_lane(line, site, town, None)
        pair, plain, real, k = end
        road = self.road(*pair)
        course = plain[min(k + 4, len(plain) - 1)] - plain[max(k - 4, 0)]
        come = plain[k] - path[max(len(path) - 3, 0)]
        wrapped = self._base.displacement._wrapped
        turn = 1 if (wrapped(course[None]) * wrapped(come[None])).sum() >= 0 else -1
        at, stretches = 0, []
        if road is not None:
            at, stretches = int(self._gap(road.before, real[k]).argmin()), road.led
            last = len(road.before) - 1 if turn > 0 else 0
            if any(a - 2 <= at <= b + 2 and a <= last <= b for a, b in stretches):
                turn = -turn  # that end of the road lies elsewhere now
        found = []
        for side in (turn, -turn):
            ahead = _REACH
            for start, stop in stretches[::-side]:  # on until the road is where it was drawn first
                if start - 2 <= at + side * ahead <= stop + 2:
                    ahead = max((stop - at) * side, (start - at) * side) + 2
            on = plain[np.clip(k + side * np.arange(1, ahead + 1), 0, len(plain) - 1)]
            line = np.concatenate((self._dense(np.concatenate((path[:-1], plain[k : k + 1]))), on))
            line = self._rounded(self._continuous(line), False, False)[1]
            lane = self._led_lane(line, site, town, road)
            if lane is None or road is None or not road.lines:
                return lane
            # Water beside the road can keep it from the road on one side, or make it cross twice.
            apart = self._gap(np.concatenate(road.lines), lane.lines[-1][-1]).min() > 0.01
            beside = [
                min((self._gap(d.centre[None], deck.centre)[0] for d in road.decks), default=0)
                for deck in lane.decks
            ]
            twice = sum(1 < gap < AROUND_M for gap in beside)
            if not (apart or lane.gaps or twice):
                return lane
            found.append((len(lane.gaps), apart, twice, len(found), lane))
        return min(found)[-1]

    def _led_lane(
        self, line: NDArray, site: Settlement, town: Settlement | None, road: _Road | None
    ) -> _Road | None:
        """What of a lane is outside its settlement and the town and not a part of the road."""
        inside = np.flatnonzero(self._gap(line, site.point) <= site.kind.radius_m)
        line = line[inside[-1] :] if inside.size else line
        if town is not None:
            inside = np.flatnonzero(self._gap(line, town.point) < TOWN.radius_m)
            line = line[: inside[0] + 1] if inside.size else line
        seen = self._wet(line) if len(line) > 1 else None
        if seen is None:
            return None
        lane = self._over(line, seen[1])
        return self._merged(lane, road) if road is not None and road.lines else lane

    def _merged(self, lane: _Road, other: _Road) -> _Road | None:
        """A lane without what runs beside another way, bent into it before and after."""
        drawn, lines, decks = np.concatenate(other.lines), [], []
        for line in lane.lines:
            gaps = np.array([self._gap(drawn, point).min() for point in line])
            rows = np.flatnonzero(gaps <= BESIDE_M)
            runs = np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1)
            rest, moved = np.ones(len(line), dtype=bool), line.copy()
            for run in runs:
                if len(run) < BLEND:  # it only crosses
                    continue
                first, last = run[0], run[-1]
                rest[first : last + 1] = False
                for at, step, end in ((first, 1, 0), (last, -1, len(line) - 1)):
                    if at == end:
                        continue
                    part = np.clip(at + step * np.arange(BLEND), first, last)
                    share = np.linspace(0, 1, BLEND)[:, None]
                    share = share**2 * (3 - 2 * share)
                    near = drawn[[self._gap(drawn, point).argmin() for point in line[part]]]
                    bent = line[part] + share * self._base.displacement._wrapped(near - line[part])
                    moved[part] = _unit(bent) if self._sphere else bent
                    rest[part] = True
            keep = np.flatnonzero(rest)
            for piece in np.split(keep, np.flatnonzero(np.diff(keep) > 1) + 1):
                if len(piece) > 1:
                    lines.append(moved[piece])
        if not lines:
            return None
        kept = np.concatenate(lines)
        for deck in lane.decks:
            own = min((self._gap(d.centre[None], deck.centre)[0] for d in other.decks), default=9)
            # A deck that an earlier way took over stays, whichever ways are looked at here.
            taken = self._gap(np.concatenate(lane.lines), deck.centre).min() > deck.length_m
            if own < 1 or taken or self._gap(kept, deck.centre).min() <= deck.length_m:
                decks.append(deck)
        return replace(lane, lines=lines, decks=decks)


def _strokes(
    world: WorldDefinition, region: Region, line: tuple, width: float = ROAD_WIDTH_M
) -> list[NDArray]:
    """The parts of a road that show in a region, as pieces with a start and end in grid metres."""
    pieces = np.stack(_segments(world, region, np.stack(line, axis=1), False), axis=1)
    turns = np.zeros(1)
    if world.boundary == "wrap_x":  # the nearest copy, and one to each side
        middle = region.x_m + region.width / 2 - pieces[:, 0, 0]
        pieces[..., 0] += (np.rint(middle / world.width_m) * world.width_m)[:, None]
        turns = np.arange(-1, 2) * world.width_m
    low = np.array((region.x_m, region.y_m)) - width / 2
    high = low + (region.width, region.height) + width
    runs = []
    for turn in turns:
        copy = pieces + (turn, 0)
        shows = (copy.max(axis=1) >= low) & (copy.min(axis=1) <= high)
        rows = np.flatnonzero(shows.all(axis=1))
        runs += [copy[r] for r in np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1) if r.size]
    return runs


def _paint(
    mask: NDArray[np.bool_], region: Region, run: NDArray, width: float, square: bool = False
) -> None:
    """Mark the pixels whose centre lies within half of `width` of the pieces.

    A `square` end has nothing beyond it, others are round.
    """
    half = width / 2
    corner = np.array((region.x_m, region.y_m))
    for a, b in run:
        low = np.maximum(np.floor(np.minimum(a, b) - half).astype(int), corner)
        high = np.minimum(np.ceil(np.maximum(a, b) + half).astype(int), corner + mask.shape[::-1])
        if (high <= low).any():
            continue
        x, y = (np.arange(*ends) + 0.5 for ends in zip(low, high, strict=True))
        x, y = x[None, :] - a[0], y[:, None] - a[1]
        dx, dy = b - a
        along = (x * dx + y * dy) / max(dx**2 + dy**2, 1e-12)
        t = np.clip(along, 0, 1)
        columns, rows = (slice(*ends) for ends in zip(low - corner, high - corner, strict=True))
        near = np.hypot(x - t * dx, y - t * dy) <= half
        mask[rows, columns] |= near & (along == t) if square else near


def _crossing(world: WorldDefinition, region: Region, deck: Deck, run: NDArray, pixels) -> dict:
    """The record of a bridge or ford without the roads that use it."""
    names = ("lon", "lat") if world.geometry == "sphere" else ("x_m", "y_m")
    digits = 8 if world.geometry == "sphere" else 2
    moved = _geography(world).base.displacement
    world_ends = np.round(np.stack(moved.positions(deck.ends), axis=1), digits).tolist()
    ends = run[0] - (region.x_m, region.y_m)
    ground = []
    for x, y in np.floor(ends).astype(int).tolist():
        inside = 0 <= x < region.width and 0 <= y < region.height
        height = float(pixels[y, x]) / 65535 * world.height_range_m if inside else 0.0
        ground.append(world.height_min_m + height if inside else None)
    return {
        "ends": np.round(ends, 2).tolist(),
        "world_ends": [dict(zip(names, end, strict=True)) for end in world_ends],
        "length_m": round(deck.length_m, 2),
        "river_id": deck.river_id,
        "river_width_m": deck.river_width_m,
        "ground_m": ground,
    }


def region_roads(
    world: WorldDefinition,
    region: Region,
    sites: Sites,
    pixels: NDArray[np.uint16],
    category: NDArray[np.uint8],
    preview: NDArray[np.uint8],
    major: Major | None = None,
) -> tuple[dict[str, list[dict]], NDArray[np.uint8], NDArray[np.uint8]]:
    """The records and mask of the roads of a region, and a copy of `preview` that shows them."""
    base, lattice = sites.geography.base, sites.geography.lattice

    def sampled(margin: float) -> NDArray[np.float64]:
        x, y = (
            start + np.append(np.arange(-margin, size + margin, SAMPLE), size + margin)
            for start, size in ((region.x_m, region.width), (region.y_m, region.height))
        )
        return base.displacement.points(*_positions(world, region, x[None, :], y[:, None]))

    own = sampled(0.0)

    def near(place: NDArray, reach: float) -> bool:
        return bool(_gap_m(base, own, place).min() <= reach + SAMPLE)

    # Nearly all water that the roads ask for lies within 640 m; what does not is asked for later.
    network = Network(sites, near, sampled(640.0), major)
    # A road leaves the tiles it is searched in no further than its cells are bent and it is led
    # round water.
    margin = sum(base.displacement.amplitude_m(length) for length in BEND_M) + ROAD_REACH_M
    tiles = {tuple(tile) for tile in np.unique(lattice.tiles(sampled(margin)), axis=0).tolist()}
    ways = {}
    for tile in sorted(tiles):
        for home, lane in network.lanes(tile).items():
            if home is None:
                own_id = _tile_id(lattice, tile)
                ways[f"road:{own_id}"] = lane, "road", ROAD_WIDTH_M, own_id, own_id
                continue
            own_id = _tile_id(sites.geography.tilings[VILLAGE.split].lattice, home)
            ways[f"lane:{own_id}"] = lane, "lane", LANE_WIDTH_M, own_id, _tile_id(lattice, tile)
    around = {other for tile in tiles for other in network.neighbours(tile).values()}
    for other in sorted(around):
        node = network.node(other)
        if node is not None and near(node.place, NODE_REACH_M + ROAD_REACH_M):
            tiles.add(other)

    def strokes(line: NDArray, width: float) -> list[NDArray]:
        place = base.displacement.positions(line)
        return _strokes(world, region, place, max(width, ROAD_WIDTH_M))

    names = ("lon", "lat") if world.geometry == "sphere" else ("x_m", "y_m")
    digits = 8 if world.geometry == "sphere" else 2
    records, crossings = [], {}
    painted = {name: np.zeros(category.shape, dtype=bool) for name in ROAD_COLOURS}
    for a, b in sorted({pair for tile in tiles for pair in network.pairs(tile)}):
        road = network.road(a, b) if network.may_show(a, b) else None
        if road is not None:
            ends = [_tile_id(lattice, tile) for tile in (a, b)]
            follows = major is not None and (a, b) in major.pairs
            kind = ("major", MAJOR_WIDTH_M) if follows else ("road", ROAD_WIDTH_M)
            ways["road:" + "/".join(ends)] = road, *kind, *ends
    for name, (road, kind, width, start, end) in sorted(ways.items(), key=lambda way: way[0]):
        runs = [run for line in road.lines for run in strokes(line, width)]
        for deck in road.decks:  # also those of a lane that shows only as a part of another
            over = "ford" if deck.ford else "bridge"
            for run in strokes(deck.ends, width):
                _paint(painted[over], region, run, width, square=True)
                middle = np.stack(base.displacement.positions(deck.centre[None]), axis=1)[0]
                place = ":".join(f"{value:.{digits - 2}f}" for value in middle)
                key = f"{over}:{place}"
                if key not in crossings:
                    record = _crossing(world, region, deck, run, pixels)
                    crossings[key] = {"id": key, "road_ids": [], "width_m": 0.0} | record
                record = crossings[key]
                record["width_m"] = max(record["width_m"], width)
                if name not in record["road_ids"]:
                    record["road_ids"].append(name)
        if not runs:
            continue
        for run in runs:
            _paint(painted[kind], region, run, width)
        lines = [np.concatenate((run[:, 0], run[-1:, 1])) for run in runs]
        gaps = [np.stack(base.displacement.positions(gap[None]), axis=1)[0] for gap in road.gaps]
        records.append(
            {
                "id": name,
                "class": kind,
                "from": start,
                "to": end,
                "lines": [np.round(p - (region.x_m, region.y_m), 2).tolist() for p in lines],
                "gaps": [
                    dict(zip(names, np.round(gap, digits).tolist(), strict=True))
                    for gap, place in zip(gaps, road.gaps, strict=True)
                    if near(place, 0.0)
                ],
            }
        )
    for name in ("lane", "road", "major"):
        painted[name] &= category == 0
    mask, preview = np.zeros(category.shape, dtype=np.uint8), preview.copy()
    for name in ("lane", "road", "major", "ford", "bridge"):  # the last wins
        mask[painted[name]] = ROAD_LEGEND[name]
        preview[painted[name]] = ROAD_COLOURS[name]
    crossings = [crossings[key] for key in sorted(crossings)]
    found = {
        "roads": records,
        "bridges": [record for record in crossings if record["id"].startswith("bridge")],
        "fords": [record for record in crossings if record["id"].startswith("ford")],
    }
    return found, mask, preview


def region_road_metadata(metadata: dict) -> dict:
    """Add the roads and the constants behind them to the metadata of a region export."""
    omitted = [layer for layer in metadata["omitted_layers"] if layer != "roads"]
    return metadata | {
        "omitted_layers": omitted,
        "roads": {
            "layer": ROADS_LAYER,
            "records": ROAD_RECORDS_LAYER,
            "legend": ROAD_LEGEND,
            "classes_placed": ["lane", "road", "major"],
            "mask": (
                "uint8; dry pixels whose centre is within half of width_m of a line; bridges and "
                "fords also cover the water between their ends"
            ),
            "width_m": ROAD_WIDTH_M,
            "major_width_m": MAJOR_WIDTH_M,
            "lane_width_m": LANE_WIDTH_M,
            "stream": ROADS_STREAM,
            "cell_m": CELL_M,
            "bend_lengths_m": list(BEND_M),
            "cost": {
                "wander": [{"length_m": m, "share": share} for m, share in WANDER_M.items()],
                "least": LEAST_COST,
                "slope_degrees": SLOPE_DEG,
                "beside_backbone_water": RIVER_COST,
                "beside_water_m": RIVER_M,
                "beside_blocked_cells": SHORE_COST,
                "share_on_earlier_ways": SHARED_COST,
            },
            "lane_joins_within_m": BESIDE_M,
            "max_slope_degrees": MAX_SLOPE_DEG,
            "detour_m": DETOUR_M,
            "major_detour_m": MAJOR_DETOUR_M,
            "dry_line_step_m": DRY_STEP_M,
            "node_cells": NODE_CELLS,
            "town_reach_m": TOWN_REACH_M,
            "town_cell_m": CELL_M / APPROACH_SPLIT,
            "node_reach_m": NODE_REACH_M,
            "same_side_cosine": SAME_SIDE,
            "tip_cells": TIP_CELLS,
            "rounding_m": ROUND_M,
            "point_step_m": STEP_M,
            "water": WATER_RULES,
        },
    }


def region_road_document(world: WorldDefinition, region: Region, found: dict) -> dict:
    """The roads.json payload."""
    return {
        "format": "regional-roads-v1",
        "world_id": world.world_id,
        "seed": world.seed,
        "generator_version": world.generator_version,
        "grid": asdict(region),
        **found,
    }
