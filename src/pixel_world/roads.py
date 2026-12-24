"""Roads between the town tiles of a saved world, the same in every region; no I/O.

Neighbouring tiles of the settlement lattice are joined by the cheapest way over the ground between
them, searched on cells about 64 m wide. Those cells are bent by noise and the way is rounded, so no
road shows a grid. A road depends on the world and the tiles near it alone. Water finer than the
backbone is not looked at yet: a road is not painted where it meets water.
"""

import heapq
import math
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
from pixel_world.seeds import step_rng
from pixel_world.settlements import TOWN, Sites, _box_centre, _gap_m, _ground, _tile_id
from pixel_world.world import WorldDefinition

ROADS_LAYER = "roads.png"
ROAD_RECORDS_LAYER = "roads.json"
ROADS_PREVIEW_LAYER = "roads-preview.png"
ROAD_LEGEND = {"none": 0, "road": 2}  # 1, 3, 4 and 5 are kept for lanes, major roads and crossings
ROAD_WIDTH_M = 5.0
ROAD_COLOUR = (96, 52, 24)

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
DRY_STEP_M = 128.0
NODE_CELLS = 6  # how far a node may move to dry ground
TOWN_REACH_M = 768.0  # from the node; nearer, a road heads for the town itself
NODE_REACH_M = 1024.0  # what depends on the town or the other roads of a node lies this near
AHEAD_CELLS = 8  # how far a road is followed into the next one, before the rounding
SAME_SIDE = 0.5  # cosine; roads that all come from one side of a node just end there
TIP_CELLS = 5  # left out on both sides of a turn over 90 degrees where two ways are joined
SHARED_COST = 0.5  # of the cost near a node, on the ways of roads that are already led there
STEP_M = 8.0
ROUND_M = 64.0  # standard deviation of the rounding along a road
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


def _search(cost: NDArray, start: int, goal: int = -1) -> list[int]:
    """The cell before each one on the cheapest ways from start, over the whole grid or to goal."""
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
    best, before = [math.inf] * len(flat), [-1] * len(flat)
    start, goal = inner(start), inner(goal) if goal >= 0 else -1
    best[start] = 0.0
    queue = [(0.0, start)]
    while queue:
        far, cell = heapq.heappop(queue)
        if far > best[cell]:
            continue
        if cell == goal:
            break
        for step, price in moves:
            to = cell + step
            total = far + price[cell]
            if total < best[to]:
                best[to], before[to] = total, cell
                heapq.heappush(queue, (total, to))
    found = np.array(before).reshape(padded.shape)[2:-2, 2:-2].ravel()
    return np.where(
        found < 0, -1, (found // width - 2) * cost.shape[1] + found % width - 2
    ).tolist()


def _follow(before: list[int], cell: int) -> list[int]:
    """The way from cell back to where the search started."""
    way = [cell]
    while before[way[-1]] >= 0:
        way.append(before[way[-1]])
    return way


class Network:
    """The roads of a world, each found when first asked for.

    `near` tells whether a real place lies within some metres of the region: only there are towns
    and the meetings of roads worked out.
    """

    def __init__(self, sites: Sites, near: Callable[[NDArray, float], bool]) -> None:
        self._sites, self._geo, self._near = sites, sites.geography, near
        self._base, self._lattice = self._geo.base, self._geo.lattice
        world = self._world = self._base.world
        self._sphere = world.geometry == "sphere"
        if self._sphere:
            tile = (world.radius_m * math.pi / 2 / self._lattice.columns,) * 2
        else:
            tile = world.width_m / self._lattice.columns, world.height_m / self._lattice.rows
        self._split = tuple(max(2, round(side / CELL_M)) for side in tile)
        self._cell_m = tuple(side / n for side, n in zip(tile, self._split, strict=True))
        salts = step_rng(world.seed, ROADS_STREAM).integers(0, 2**64, 5, np.uint64)
        self._bends = list(zip(BEND_M, salts[:3], strict=True))
        self._wander = list(zip(WANDER_M.items(), salts[3:], strict=True))
        self._nodes, self._dry, self._joined = {}, {}, {}
        self._boxes, self._routes, self._met = {}, {}, {}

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
        cost = np.ones(shape)
        for (length, share), salt in self._wander:
            cost += share * self._noise(places, length, salt).reshape(shape)
        cost = np.maximum(cost, LEAST_COST) + (slope / SLOPE_DEG) ** 2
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
        """The middle of the box a town of this tile lies in, moved off water; None without land."""
        if tile not in self._nodes:
            self._nodes[tile] = self._find_node(tile)
        return self._nodes[tile]

    def _find_node(self, tile: Tile) -> _Node | None:
        for kind in (TOWN, replace(TOWN, unsettled_biomes=())):  # roads also cross deserts
            centre = _box_centre(self._geo, kind, tile, True)
            if centre is not None:
                break
        else:
            return None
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
            return None
        row, column = divmod(best, len(ranges[0]))
        return _Node((ranges[0][column], ranges[1][row]), points[best], places[best])

    def _dry_line(self, a: NDArray, b: NDArray) -> bool:
        step = self._base.displacement._wrapped((b - a)[None])
        count = max(2, math.ceil(self._gap(a[None], b)[0] / DRY_STEP_M))
        points = a + np.linspace(0, 1, count)[:, None] * step
        if self._sphere:
            points = _unit(points)
        _, land, carrier = _ground(self._geo, points)
        return bool((land & ~self._geo.fresh._lakes.contain(carrier)).all())

    def joined(self, a: Tile, b: Tile) -> bool:
        """Whether two neighbours are joined: no third tile next to both lies between them."""
        a, b = sorted((a, b))
        if (a, b) not in self._joined:
            self._joined[a, b] = self._join(a, b)
        return self._joined[a, b]

    def _join(self, a: Tile, b: Tile) -> bool:
        ends = [self.node(a), self.node(b)]
        if None in ends:
            return False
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
        before = _search(cost, first, last)
        if before[last] < 0:
            return None
        return points[_follow(before, last)[::-1]]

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
            self._boxes[a, b] = tuple(
                own[max(min(at) - round(DETOUR_M / m), 0) : max(at) + round(DETOUR_M / m) + 1]
                for own, at, m in zip(tiles, zip(*nodes, strict=True), self._cell_m, strict=True)
            )
        return self._boxes[a, b]

    def may_show(self, a: Tile, b: Tile) -> bool:
        """Whether the region is near enough to a node or to where the way is searched."""
        if any(self._near(self.node(tile).place, NODE_REACH_M) for tile in (a, b)):
            return True
        some = (own[::SPARSE_CELLS] for own in self._box(a, b))
        places = self._bent(self._cells(a, *some)[0])
        return any(self._near(place, 2 * SPARSE_CELLS * CELL_M) for place in places)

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
        land. Each uses the ways found before it where it can.
        """
        if tile in self._met:
            return self._met[tile]
        node, paths = self.node(tile), self._paths(tile)
        town = self._sites.at(TOWN, tile)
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

            main = min(combinations(paths, 2), key=turn)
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
            way = _follow(_search(cost * share, goals[pair], cells[pair]), cells[pair])
            if way[-1] != goals[pair] or len(way) == 1:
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

    def line(self, a: Tile, b: Tile) -> NDArray[np.float64] | None:
        """Real points of a road about STEP_M apart; right near the region, rough elsewhere."""
        path = self.route(a, b)
        if path is None:
            return None
        (start, off), (end, on) = (
            self._ends(tile)[a, b]
            if self._near(self.node(tile).place, NODE_REACH_M)
            else (way, False)
            for tile, way in ((a, path[::-1]), (b, path))
        )
        middle = len(path) // 2  # both ends leave it as it is
        line = self._dense(np.concatenate((start[len(path) - middle :][::-1], end[middle:])))
        for more in (on, off):  # turned round twice
            if not more:  # an end the rounding shall not move
                line = np.concatenate((line, 2 * line[-1] - line[-_REACH - 1 : -1][::-1]))
            line = line[::-1]
        line = np.stack([np.convolve(axis, _KERNEL, mode="valid") for axis in line.T], axis=1)
        line = self._bent(_unit(line) if self._sphere else line)
        for tile, more in ((a, off), (b, on)):
            line = line[::-1]
            place = self.node(tile).place
            if more:  # past the node it is the other road's line, which it has long joined
                inside = np.flatnonzero(self._gap(line, place) < NODE_REACH_M - CELL_M)
                line = line[: inside[-1] + 1] if inside.size else line
            elif self._near(place, NODE_REACH_M) and (town := self._sites.at(TOWN, tile)):
                inside = np.flatnonzero(self._gap(line, town.point) < TOWN.radius_m)
                line = line[: inside[0] + 1] if inside.size else line
        return line


def _strokes(world: WorldDefinition, region: Region, line: tuple) -> list[NDArray]:
    """The parts of a road that show in a region, as pieces with a start and end in grid metres."""
    pieces = np.stack(_segments(world, region, np.stack(line, axis=1), False), axis=1)
    turns = np.zeros(1)
    if world.boundary == "wrap_x":  # the nearest copy, and one to each side
        middle = region.x_m + region.width / 2 - pieces[:, 0, 0]
        pieces[..., 0] += (np.rint(middle / world.width_m) * world.width_m)[:, None]
        turns = np.arange(-1, 2) * world.width_m
    low = np.array((region.x_m, region.y_m)) - ROAD_WIDTH_M / 2
    high = low + (region.width, region.height) + ROAD_WIDTH_M
    runs = []
    for turn in turns:
        copy = pieces + (turn, 0)
        shows = (copy.max(axis=1) >= low) & (copy.min(axis=1) <= high)
        rows = np.flatnonzero(shows.all(axis=1))
        runs += [copy[r] for r in np.split(rows, np.flatnonzero(np.diff(rows) > 1) + 1) if r.size]
    return runs


def _paint(mask: NDArray[np.bool_], region: Region, run: NDArray) -> None:
    """Mark the pixels whose centre lies within half a road width of the pieces."""
    half = ROAD_WIDTH_M / 2
    corner = np.array((region.x_m, region.y_m))
    for a, b in run:
        low = np.maximum(np.floor(np.minimum(a, b) - half).astype(int), corner)
        high = np.minimum(np.ceil(np.maximum(a, b) + half).astype(int), corner + mask.shape[::-1])
        if (high <= low).any():
            continue
        x, y = (np.arange(*ends) + 0.5 for ends in zip(low, high, strict=True))
        x, y = x[None, :] - a[0], y[:, None] - a[1]
        (dx, dy), square = b - a, max(((b - a) ** 2).sum(), 1e-12)
        t = np.clip((x * dx + y * dy) / square, 0, 1)
        columns, rows = (slice(*ends) for ends in zip(low - corner, high - corner, strict=True))
        mask[rows, columns] |= np.hypot(x - t * dx, y - t * dy) <= half


def region_roads(
    world: WorldDefinition,
    region: Region,
    sites: Sites,
    category: NDArray[np.uint8],
    preview: NDArray[np.uint8],
) -> tuple[list[dict], NDArray[np.uint8], NDArray[np.uint8]]:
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

    network = Network(sites, near)
    # A road leaves the tiles it is searched in no further than its cells are bent.
    bend = sum(base.displacement.amplitude_m(length) for length in BEND_M)
    tiles = {tuple(tile) for tile in np.unique(lattice.tiles(sampled(bend)), axis=0).tolist()}
    around = {other for tile in tiles for other in network.neighbours(tile).values()}
    for other in sorted(around):
        node = network.node(other)
        if node is not None and near(node.place, NODE_REACH_M):
            tiles.add(other)

    records = []
    painted = np.zeros(category.shape, dtype=bool)
    for a, b in sorted({pair for tile in tiles for pair in network.pairs(tile)}):
        line = network.line(a, b) if network.may_show(a, b) else None
        if line is None:
            continue
        runs = _strokes(world, region, base.displacement.positions(line))
        if not runs:
            continue
        for run in runs:
            _paint(painted, region, run)
        lines = [np.concatenate((run[:, 0], run[-1:, 1])) for run in runs]
        ends = [_tile_id(lattice, tile) for tile in (a, b)]
        records.append(
            {
                "id": "road:" + "/".join(ends),
                "class": "road",
                "from": ends[0],
                "to": ends[1],
                "lines": [np.round(p - (region.x_m, region.y_m), 2).tolist() for p in lines],
            }
        )
    painted &= category == 0
    preview = preview.copy()
    preview[painted] = ROAD_COLOUR
    return records, painted * np.uint8(ROAD_LEGEND["road"]), preview


def region_road_metadata(metadata: dict) -> dict:
    """Add the roads and the constants behind them to the metadata of a region export."""
    omitted = [layer for layer in metadata["omitted_layers"] if layer != "roads"]
    return metadata | {
        "omitted_layers": omitted,
        "roads": {
            "layer": ROADS_LAYER,
            "records": ROAD_RECORDS_LAYER,
            "legend": ROAD_LEGEND,
            "classes_placed": ["road"],
            "mask": "uint8; dry pixels whose centre is within half of width_m of a line",
            "width_m": ROAD_WIDTH_M,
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
                "share_on_other_roads_near_nodes": SHARED_COST,
            },
            "max_slope_degrees": MAX_SLOPE_DEG,
            "detour_m": DETOUR_M,
            "dry_line_step_m": DRY_STEP_M,
            "node_cells": NODE_CELLS,
            "town_reach_m": TOWN_REACH_M,
            "town_cell_m": CELL_M / APPROACH_SPLIT,
            "node_reach_m": NODE_REACH_M,
            "same_side_cosine": SAME_SIDE,
            "tip_cells": TIP_CELLS,
            "rounding_m": ROUND_M,
            "point_step_m": STEP_M,
        },
    }


def region_road_document(world: WorldDefinition, region: Region, records: list[dict]) -> dict:
    """The roads.json payload."""
    return {
        "format": "regional-roads-v1",
        "world_id": world.world_id,
        "seed": world.seed,
        "generator_version": world.generator_version,
        "grid": asdict(region),
        "roads": records,
    }
