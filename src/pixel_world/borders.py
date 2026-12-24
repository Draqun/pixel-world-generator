"""Countries of a saved world: one label per triangle of the water backbone; no I/O.

Countries depend on the world alone, so every export gives the same ones. Capitals are major towns.
All capitals grow at once over the triangles of the backbone mesh; a triangle belongs to the capital
that reaches it most cheaply, so every country is one piece.
"""

import heapq
import math
from collections.abc import Callable
from dataclasses import dataclass, replace

import numpy as np
from numpy.typing import NDArray

from pixel_world.noise import value_noise
from pixel_world.overview import geography_field, world_to_overview
from pixel_world.seeds import step_rng
from pixel_world.settlements import TOWN, Settlement, Sites, _geography, major_tiles
from pixel_world.world import WorldDefinition
from pixel_world.world_overview_water import overview_water_preview
from pixel_world.world_water import WorldBackbone

BORDER_LAYER = "borders.png"
BORDER_RECORDS_LAYER = "borders.json"
BORDER_PREVIEW_LAYER = "borders-preview.png"

CAPITALS_STREAM, TERRAIN_STREAM, SIZES_STREAM = (
    f"borders.{name}" for name in ("capitals", "terrain", "sizes")
)
LAND_PER_COUNTRY_KM2 = 500.0  # countries = sqrt(land / this)
CAPITAL_SHARE = 0.6  # above two, at most this share of the major towns become capitals
# Costs of growth, in backbone cells unless named otherwise.
CLIMB_M = 15.0  # this much height difference costs as much as one cell
RIVER_M, RIVER_FULL_M, RIVER_COST = 4.0, 16.0, 4.0  # crossing a river at least RIVER_M wide
DIVIDE_COST = 2.0  # crossing from one large sub-basin to another
SEA_FACTOR = 6.0
NOISE = ((0.6, 6.0), (0.4, 2.0), (0.35, 0.7))  # weight and wavelength in cells
NOISE_STRENGTH = 0.9
BASIN_SHARE, BASIN_CELLS = 60, 6  # a large tributary drains this share of the land or this many
SPEED_SPREAD = 0.45  # a country's speed is exp(uniform(-this, this))
TIDY_PASSES = 3
CORNER_ROUNDS = 6  # of averaging the corner weights that draw the line


def check_borders(world: WorldDefinition, borders: bool) -> None:
    """Reject an unsupported request before any generation or write."""
    if borders and world.hydrology.model == "none":
        raise ValueError(
            "borders are unavailable for a world without hydrology; "
            "drop --borders, or create a project with --hydrology hierarchical"
        )


def country_count(land_km2: float, towns: int) -> int:
    """By land area: at least 2 where there are 2 major towns, none where there is none."""
    wanted = min(round(math.sqrt(land_km2 / LAND_PER_COUNTRY_KM2)), round(CAPITAL_SHARE * towns))
    return min(towns, max(2, wanted))


@dataclass(frozen=True)
class Graph:
    """The triangles of a backbone mesh, which of them touch and what it costs to cross."""

    centres: NDArray[np.float64]  # carrier points; metres on spheres too (not unit vectors)
    edges: NDArray[np.int64]  # (edges, 2): the mesh corners each shared edge joins
    area_km2: NDArray[np.float64]
    sea: NDArray[np.bool_]
    pairs: NDArray[np.int64]  # (edges, 2): triangles that share an edge
    cost: NDArray[np.float64]  # to cross that edge
    river_m: NDArray[np.float64]  # width of the backbone river on that edge, or 0
    period_m: float | None  # of x on a wrapped world

    def neighbours(self) -> list[list[tuple[int, float, float]]]:
        """Per triangle: (other triangle, cost, river width), in edge order."""
        found = [[] for _ in self.sea]
        for (a, b), cost, river in zip(
            self.pairs.tolist(), self.cost.tolist(), self.river_m.tolist(), strict=True
        ):
            found[a].append((b, cost, river))
            found[b].append((a, cost, river))
        return found


def _river_widths(base: WorldBackbone, edges: NDArray) -> NDArray[np.float64]:
    """Width of the backbone river that runs along each mesh edge (vertex pairs), or 0."""
    mesh = base.mesh
    cell = {name: i for i, name in enumerate(mesh.cell_ids)}
    vertex = {name: i for i, name in enumerate(mesh.vertex_ids)}
    centre = mesh.triangles[::8, 0]
    width = {}
    for feature in base.features:
        if feature.kind in ("river", "world-outlet") and feature.width_m > 0:
            nodes = [int(centre[cell[n]]) if n in cell else vertex[n] for n in feature.nodes]
            for a, b in zip(nodes[:-1], nodes[1:], strict=True):
                width[min(a, b), max(a, b)] = feature.width_m
    return np.array([width.get((a, b), 0.0) for a, b in edges.tolist()])


def _sub_basins(base: WorldBackbone) -> NDArray[np.int64]:
    """Per cell, the cell where its sub-basin ends: at the sea, or where a large tributary joins."""
    drainage, areas = base.drainage, base.mesh.areas_m2
    drained = drainage.accumulation_m2
    large = max(areas[~drainage.sea].sum() / BASIN_SHARE, areas.mean() * BASIN_CELLS)
    basin = np.arange(len(areas))
    for i in np.argsort(drainage.rank):  # every target precedes its sources
        j = drainage.targets[i]
        if (
            j >= 0
            and not drainage.sea[j]
            and not (drained[i] >= large and drained[j] > 2 * drained[i])
        ):
            basin[i] = basin[j]
    return basin


def backbone_graph(base: WorldBackbone) -> Graph:
    """The mesh triangles as a graph; the cost of an edge does not depend on the direction."""
    world, mesh = base.world, base.mesh
    sphere = world.geometry == "sphere"
    period = world.width_m if world.boundary == "wrap_x" else None
    centres = mesh.triangle_points.mean(axis=1)
    if sphere:
        centres /= np.linalg.norm(centres, axis=1)[:, None]
        x, y, z = centres.T
        first, second = np.rad2deg(np.arctan2(y, x)), np.rad2deg(np.arctan2(z, np.hypot(x, y)))
        centres = centres * world.radius_m
        cell_m = math.pi / 2 * world.radius_m / mesh.layout.columns
    else:
        centres = centres[:, :2]
        first = centres[:, 0] % world.width_m if period else centres[:, 0]
        second = centres[:, 1]
        cell_m = max(world.width_m / mesh.layout.columns, world.height_m / mesh.layout.rows)
    field = geography_field(world, first, second, step_rng(world.seed, "world.geography"))
    height = world.height_min_m + field * world.height_range_m
    cell = np.arange(len(centres)) // 8

    triangles = mesh.triangles
    ends = np.sort(np.stack((triangles, np.roll(triangles, -1, axis=1)), axis=2), axis=2)
    ends = ends.reshape(-1, 2)
    keys = ends[:, 0] * len(mesh.vertex_ids) + ends[:, 1]
    order = np.argsort(keys, kind="stable")
    same = np.flatnonzero(keys[order][1:] == keys[order][:-1])
    pairs = np.stack((order[same], order[same + 1]), axis=1) // 3
    a, b = pairs.T
    edges = ends[order[same]]
    river = _river_widths(base, edges)

    delta = centres[a] - centres[b]
    if period:
        delta[:, 0] -= np.rint(delta[:, 0] / period) * period
    rough = np.zeros(len(centres))
    salts = step_rng(world.seed, TERRAIN_STREAM).integers(0, 2**64, len(NOISE), dtype=np.uint64)
    for (weight, cells), salt in zip(NOISE, salts, strict=True):
        length = cells * cell_m
        lattice = tuple(centres.T / length)
        across = None
        if period:  # a whole number of lattice cells around the world
            across = max(2, round(period / length))
            lattice = (centres[:, 0] / period * across, lattice[1])
        rough += weight * value_noise(lattice, salt, across)
    basin = _sub_basins(base)[cell]
    big = river >= RIVER_M
    cost = np.linalg.norm(delta, axis=1) * np.exp(NOISE_STRENGTH * (rough[a] + rough[b]))
    cost += cell_m * (
        np.abs(height[a] - height[b]) / CLIMB_M
        + RIVER_COST * np.minimum(river / RIVER_FULL_M, 1) * big
        + DIVIDE_COST * ((basin[a] != basin[b]) & ~big)
    )
    sea = base.drainage.sea[cell]
    cost = np.where(sea[a] | sea[b], cost * SEA_FACTOR, cost)
    area = np.repeat(mesh.areas_m2 / 8e6, 8)
    return Graph(centres, edges, area, sea, pairs, cost, river, period)


def triangle_of(base: WorldBackbone, carrier: NDArray) -> NDArray[np.int64]:
    """The mesh triangle that holds each carrier point of shape (n, 2 or 3)."""
    _, cell, local = base.displacement._cells(carrier)
    x, y = local.T
    # Eight triangles around the centre, clockwise from the one along the top left edge.
    octant = np.floor((np.degrees(np.arctan2(y, x)) + 135) / 45).astype(np.int64) % 8
    return cell * 8 + octant


def _landmasses(neighbours: list, land: list[bool]) -> NDArray[np.int64]:
    """Connected land triangles numbered from 0 in triangle order; -1 is sea."""
    part, count = [-1] * len(land), 0
    for start, dry in enumerate(land):
        if dry and part[start] < 0:
            part[start], stack = count, [start]
            while stack:
                for other, _, _ in neighbours[stack.pop()]:
                    if land[other] and part[other] < 0:
                        part[other] = count
                        stack.append(other)
            count += 1
    return np.array(part)


def place_capitals(
    graph: Graph,
    part: NDArray,
    at: NDArray,
    count: int,
    rng: np.random.Generator,
    accept: Callable[[int], bool] = lambda _: True,
) -> list[int]:
    """Which candidates (on triangles `at`) become capitals.

    Landmasses share the number by area, largest remainder first. On each, the first candidate is
    drawn and every next one is the farthest from all chosen, by straight distance. `accept` is
    asked once per candidate in turn; after a refusal the next farthest takes its place, on another
    landmass if its own has none left.
    """
    order = rng.permutation(len(at))
    here = {}
    for i in order.tolist():
        here.setdefault(int(part[at[i]]), []).append(i)
    area = {k: float(graph.area_km2[part == k].sum()) for k in sorted(here)}
    share = {k: count * size / sum(area.values()) for k, size in area.items()}
    take = {k: min(int(value), len(here[k])) for k, value in share.items()}
    for k in sorted(share, key=lambda k: (take[k] - share[k], k)):
        if sum(take.values()) < count and take[k] < len(here[k]):
            take[k] += 1
    # A landmass with fewer candidates than its share leaves the rest to the others.
    for k in sorted(area, key=lambda k: (-area[k], k)):
        take[k] += min(count - sum(take.values()), len(here[k]) - take[k])

    def gap(points: NDArray, point: NDArray) -> NDArray:
        delta = points - point
        if graph.period_m:
            delta[:, 0] -= np.rint(delta[:, 0] / graph.period_m) * graph.period_m
        return np.linalg.norm(delta, axis=1)

    chosen, asked = [], set()

    def fill(pool: list[int], wanted: int) -> None:
        pool = [i for i in pool if i not in asked]
        if wanted <= 0 or not pool:
            return
        points = graph.centres[at[pool]]
        nearest = np.full(len(pool), np.inf)
        for other in chosen:
            nearest = np.minimum(nearest, gap(points, graph.centres[at[other]]))
        while wanted and (nearest >= 0).any():
            best = int(nearest.argmax())  # the first drawn wins while nothing is chosen
            asked.add(pool[best])
            if accept(pool[best]):
                chosen.append(pool[best])
                nearest = np.minimum(nearest, gap(points, points[best]))
                wanted -= 1
            nearest[best] = -1

    for k in sorted(take, key=lambda k: (-area[k], k)):
        fill(here[k], take[k])
    fill(order.tolist(), count - len(chosen))  # refusals that emptied a landmass
    return chosen


def grow(neighbours: list, sources: list[int], speeds: list[float]) -> NDArray[np.int64]:
    """Label every triangle 1, 2, … by the source that reaches it first; 0 if none does."""
    best, label = [math.inf] * len(neighbours), [0] * len(neighbours)
    for number, source in enumerate(sources, 1):
        best[source], label[source] = 0.0, number
    queue = [(0.0, source) for source in sources]
    heapq.heapify(queue)
    while queue:
        distance, triangle = heapq.heappop(queue)
        if distance > best[triangle]:
            continue
        own = label[triangle]
        for other, cost, _ in neighbours[triangle]:
            reached = distance + cost / speeds[own - 1]
            if reached < best[other]:
                best[other], label[other] = reached, own
                heapq.heappush(queue, (reached, other))
    return np.array(label)


def tidy(neighbours: list, label: NDArray, keep: set[int]) -> NDArray[np.int64]:
    """A triangle with two neighbours of one other country joins it, unless a river parts them."""
    result = label.tolist()
    for _ in range(TIDY_PASSES):
        for triangle, near in enumerate(neighbours):
            other = [
                result[n]
                for n, _, river in near
                if river < RIVER_M and result[n] != result[triangle]
            ]
            if triangle not in keep and len(other) > len(set(other)):
                result[triangle] = max(set(other), key=other.count)
    return np.array(result)


def corner_weights(
    triangles: NDArray, graph: Graph, label: NDArray, sources: list[int]
) -> NDArray[np.float32]:
    """Per mesh corner, the weight of every country (column 0: none); they draw the line.

    Plain triangle labels give stairs, so the weights are averaged over neighbouring corners. Where
    a border runs along a river, its corners are split evenly and the third corner of each touching
    triangle is wholly its own, so the line is the river. A capital's triangle is wholly its own.
    """
    count = int(triangles.max()) + 1
    weights = np.zeros((count, int(label.max(initial=0)) + 1), dtype=np.float32)
    for corner in range(3):
        np.add.at(weights, (triangles[:, corner], label), graph.area_km2.astype(np.float32))
    weights /= weights.sum(axis=1, keepdims=True)
    u, v = graph.edges.T
    degree = np.bincount(graph.edges.ravel(), minlength=count)[:, None].astype(np.float32)
    for _ in range(CORNER_ROUNDS):
        total = np.zeros_like(weights)
        np.add.at(total, u, weights[v])
        np.add.at(total, v, weights[u])
        weights = 0.5 * weights + 0.5 * total / np.maximum(degree, 1)

    a, b = graph.pairs.T
    stretch = (label[a] != label[b]) & (graph.river_m > 0)
    on = np.zeros_like(weights)
    for end in (u, v):
        for side in (a, b):
            on[end[stretch], label[side[stretch]]] = 1
    split = on.any(axis=1)
    weights[split] = on[split] / on[split].sum(axis=1, keepdims=True)
    keys = np.minimum(u, v)[stretch] * count + np.maximum(u, v)[stretch]
    for i, j, k in ((0, 1, 2), (1, 2, 0), (2, 0, 1)):
        ends = triangles[:, [i, j]]
        touching = np.isin(ends.min(axis=1) * count + ends.max(axis=1), keys)
        third, own = triangles[touching, k], label[touching]
        third, own = third[~split[third]], own[~split[third]]
        weights[third] = 0
        weights[third, own] = 1
    for source in sources:
        weights[triangles[source]] = 0
        weights[triangles[source], label[source]] = 1
    return weights


def country_at(base: WorldBackbone, countries: "Countries", carrier: NDArray) -> NDArray[np.uint8]:
    """The country value at carrier points of shape (n, 2 or 3): a function of position alone."""
    triangles = base.mesh.triangles
    centre, ring = triangles[::8, 0], triangles[:, 1].reshape(-1, 8)
    result = np.empty(len(carrier), dtype=np.uint8)
    for start in range(0, len(carrier), 1 << 16):
        points = carrier[start : start + (1 << 16)]
        _, cell, local = base.displacement._cells(points)
        x, y = local.T
        across, along = np.abs(x), np.abs(y)
        # Barycentric weights of the centre, the middle of an edge and a corner of the cell.
        corner = np.where(y >= 0, np.where(x >= 0, 4, 6), np.where(x >= 0, 2, 0))
        middle = np.where(across >= along, np.where(x >= 0, 3, 7), np.where(y >= 0, 5, 1))
        mixed = sum(
            share[:, None] * countries.weights[vertex]
            for vertex, share in (
                (centre[cell], 1 - np.maximum(across, along)),
                (ring[cell, middle], np.abs(across - along)),
                (ring[cell, corner], np.minimum(across, along)),
            )
        )
        own = countries.labels[triangle_of(base, points)]
        mixed[np.arange(len(points)), own] += 1e-6  # a tie goes to the triangle's own country
        result[start : start + len(points)] = mixed.argmax(axis=1)
    return result


@dataclass(frozen=True)
class Countries:
    """The countries of a world, sorted by ID; country number i has value i + 1."""

    ids: tuple[str, ...]
    capitals: tuple[Settlement, ...]
    neighbours: tuple[tuple[str, ...], ...]
    labels: NDArray[np.uint8]  # per mesh triangle: a value, or 0 where there is no country
    weights: NDArray[np.float32]  # per mesh corner and value, as of `corner_weights`


def land_neighbours(base: WorldBackbone, countries: Countries) -> set[tuple[int, int]]:
    """Pairs of values that meet on land: the drawn line, sampled on every mesh triangle.

    Triangle labels would miss borders: the line leaves them and coasts cut through them.
    """
    world, moved = base.world, base.displacement
    steps = 4  # per triangle edge
    spot = [(i, j) for i in range(steps + 1) for j in range(steps + 1 - i)]
    share = np.array([(i, j, steps - i - j) for i, j in spot]) / steps
    near = np.array(
        [
            (a, spot.index((i + di, j + dj)))
            for a, (i, j) in enumerate(spot)
            for di, dj in ((1, 0), (0, 1), (1, -1))
            if (i + di, j + dj) in spot
        ]
    )
    pairs = set()
    for start in range(0, len(base.mesh.triangle_points), 4096):
        corners = base.mesh.triangle_points[start : start + 4096]
        points = np.einsum("pc,tcd->tpd", share, corners).reshape(-1, corners.shape[-1])
        first, second = moved.positions(points)
        if world.boundary == "wrap_x":
            first = first % world.width_m
        field = geography_field(world, first, second, step_rng(world.seed, "world.geography"))
        dry = world.height_min_m + field * world.height_range_m > world.sea_level_m
        value = country_at(base, countries, moved.carrier(first, second))
        value = np.where(dry, value, 0).reshape(len(corners), len(spot))
        a, b = value[:, near[:, 0]], value[:, near[:, 1]]
        meet = (a != b) & (a > 0) & (b > 0)
        low, high = np.minimum(a, b)[meet], np.maximum(a, b)[meet]
        pairs.update(zip(low.tolist(), high.tolist(), strict=True))
    return pairs


def world_countries(
    world: WorldDefinition, progress: Callable[[int, int], None] | None = None
) -> Countries:
    """Choose capitals among the major towns and grow their countries over the backbone.

    Only the capitals need a fine water search. A candidate whose block has no fitting site, or
    that would share a mesh corner with another capital, is passed over for the next one.
    `progress` is told how many capitals are found and wanted, first none of them.
    """
    geo = _geography(world)
    base, sites = geo.base, Sites(geo)
    graph = backbone_graph(base)
    neighbours = graph.neighbours()

    def triangles(points: list[NDArray]) -> NDArray[np.int64]:
        moved = base.displacement
        if not points:
            return np.empty(0, dtype=np.int64)
        return triangle_of(base, moved.carrier(*moved.positions(np.stack(points))))

    tiles = [tile for tile in major_tiles(geo) if sites.box_centre(TOWN, tile) is not None]
    centres = triangles([sites.box_centre(TOWN, tile) for tile in tiles])
    land = ~graph.sea
    land[centres] = True  # a town stands on land, though its triangle's cell may be sea
    part = _landmasses(neighbours, land.tolist())
    towns, sources, corners = [], [], set()

    def accept(i: int) -> bool:
        town = sites.at(TOWN, tiles[i])
        if town is None:
            return False
        source = int(triangles([town.point])[0])
        own = set(base.mesh.triangles[source].tolist())
        if own & corners:
            return False
        towns.append(town)
        sources.append(source)
        corners.update(own)
        if progress:
            progress(len(towns), count)
        return True

    count = country_count(float(graph.area_km2[~graph.sea].sum()), len(tiles))
    if progress:
        progress(0, count)
    rng = step_rng(world.seed, CAPITALS_STREAM)
    place_capitals(graph, part, centres, count, rng, accept)

    order = sorted(range(len(towns)), key=lambda i: towns[i].tile_id)
    towns, sources = [towns[i] for i in order], [sources[i] for i in order]
    spread = step_rng(world.seed, SIZES_STREAM).uniform(-SPEED_SPREAD, SPEED_SPREAD, len(towns))
    labels = grow(neighbours, sources, np.exp(spread).tolist())
    labels = tidy(neighbours, labels, set(sources)).astype(np.uint8)
    ids = tuple(f"country:{town.tile_id}" for town in towns)
    weights = corner_weights(base.mesh.triangles, graph, labels, sources)
    countries = Countries(ids, tuple(towns), (), labels, weights)
    near = [[] for _ in ids]
    for first, second in sorted(land_neighbours(base, countries)):
        near[first - 1].append(ids[second - 1])
        near[second - 1].append(ids[first - 1])
    return replace(countries, neighbours=tuple(tuple(sorted(row)) for row in near))


def border_raster(
    base: WorldBackbone, countries: Countries, carrier: NDArray, category: NDArray
) -> NDArray[np.uint8]:
    """Country values at carrier points (rows, columns, 2 or 3); 0 on sea (water category 1)."""
    values = country_at(base, countries, carrier.reshape(-1, carrier.shape[-1]))
    return np.where(category == 1, 0, values.reshape(category.shape)).astype(np.uint8)


def border_document(world: WorldDefinition, countries: Countries) -> dict:
    """The borders.json payload."""
    return {
        "format": "world-borders-v1",
        "world_id": world.world_id,
        "seed": world.seed,
        "generator_version": world.generator_version,
        "countries": [
            {
                "id": name,
                "value": value,
                "capital": town.settlement_id,
                "neighbours": list(near),
            }
            for value, (name, town, near) in enumerate(
                zip(countries.ids, countries.capitals, countries.neighbours, strict=True), 1
            )
        ],
    }


def border_metadata(metadata: dict) -> dict:
    """Add the borders and the constants behind them to the metadata of an overview."""
    omitted = [layer for layer in metadata["omitted_layers"] if layer != "borders"]
    return metadata | {
        "omitted_layers": omitted,
        "borders": {
            "layer": BORDER_LAYER,
            "records": BORDER_RECORDS_LAYER,
            "values": "uint8; 0 sea or no country, else the value of a country in borders.json",
            "streams": [CAPITALS_STREAM, TERRAIN_STREAM, SIZES_STREAM],
            "land_per_country_km2": LAND_PER_COUNTRY_KM2,
            "max_capital_share": CAPITAL_SHARE,
            "climb_m": CLIMB_M,
            "river_m": [RIVER_M, RIVER_FULL_M],
            "river_divide_cost_cells": [RIVER_COST, DIVIDE_COST],
            "sea_factor": SEA_FACTOR,
            "noise_weight_cells": [list(octave) for octave in NOISE],
            "noise_strength": NOISE_STRENGTH,
            "basin_share_cells": [BASIN_SHARE, BASIN_CELLS],
            "speed_spread": SPEED_SPREAD,
            "tidy_passes": TIDY_PASSES,
            "corner_rounds": CORNER_ROUNDS,
        },
    }


# No blues: they would read as water.
_PALETTE = (
    (238, 186, 84),
    (140, 196, 116),
    (222, 138, 160),
    (236, 224, 122),
    (178, 150, 208),
    (228, 132, 90),
    (110, 188, 170),
    (184, 172, 140),
)
_LINE, _MARKER = (90, 20, 20), ((4, (255, 255, 255)), (2.5, (30, 30, 30)))


def border_preview(
    world: WorldDefinition,
    countries: Countries,
    pixels: NDArray[np.uint16],
    values: NDArray[np.uint8],
    water: NDArray[np.uint8],
) -> NDArray[np.uint8]:
    """Countries tinted over relief and water, their borders dark and their capitals marked."""
    image = overview_water_preview(pixels, water)
    colours = []
    for near in countries.neighbours:
        taken = {
            colours[i] for i, other in enumerate(countries.ids[: len(colours)]) if other in near
        }
        free = [c for c in range(len(_PALETTE)) if c not in taken]
        colours.append(free[0] if free else len(colours) % len(_PALETTE))
    tint = np.zeros((len(countries.ids) + 1, 3))
    for value, colour in enumerate(colours, 1):
        tint[value] = _PALETTE[colour]
    land = (values > 0) & (water == 0)
    # Lifted grays keep low land bright; relief still shows.
    image[land] = np.rint(0.7 * tint[values[land]] + 0.3 * (96 + 0.6 * image[land]))
    line = np.zeros(values.shape, dtype=bool)
    for axis in (0, 1):
        other = np.roll(values, 1, axis)
        differ = (values != other) & (values > 0) & (other > 0)
        if axis == 0 or not (world.geometry == "sphere" or world.boundary == "wrap_x"):
            differ[(slice(None),) * axis + (0,)] = False
        line |= differ
    image[line] = _LINE
    down, right = np.mgrid[-4:5, -4:5]
    for town in countries.capitals:
        x, y = world_to_overview(world, town.first, town.second)
        for reach, colour in _MARKER:
            disc = np.hypot(down, right) <= reach
            rows = np.clip(int(y) + down[disc], 0, values.shape[0] - 1)
            columns = np.clip(int(x) + right[disc], 0, values.shape[1] - 1)
            image[rows, columns] = colour
    return image
