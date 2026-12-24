"""Generalised major water on the overview lattice; presentation only, no I/O.

Only saved backbone geometry is used, and nothing here feeds back into terrain.
"""

import math
from collections import Counter
from dataclasses import dataclass, replace

import numpy as np
from numpy.typing import NDArray

from pixel_world.conditioning import WaterConditioner, water_model
from pixel_world.displacement import Displacement
from pixel_world.overview import overview_shape, sample_positions
from pixel_world.water_refinement import WaterFootprint, polygon_area
from pixel_world.world import WorldDefinition
from pixel_world.world_water import LIMITS, WaterFeature, WorldBackbone

LEGEND = {"0": "dry", "1": "sea", "2": "lake", "3": "river"}
_SEA, _LAKE, _RIVER = 1, 2, 3
COLOURS = {_SEA: (30, 70, 150), _LAKE: (50, 130, 220), _RIVER: (40, 170, 255)}
_CHANNELS = ("river", "world-outlet")  # a wide outlet is the last reach of its river
_SUBSTEPS = 4  # line samples per overview pixel
_PIECES = 8  # parts of a carrier segment placed one by one, so a displaced course stays curved
_STEM_OFFSETS = ((0, 0), (0, 1), (1, 0), (1, 1))  # a two-pixel line in any direction


def check_overview_water(world: WorldDefinition, water: str) -> None:
    """Reject unsupported overview water requests before any generation or write."""
    if water not in ("none", "major"):
        raise ValueError(
            f"overview water {water!r} is unavailable; use none or major "
            "(detailed is region-only; exact drainage is not supported)"
        )
    if water == "major" and world.hydrology.model == "none":
        raise ValueError(
            "overview water 'major' is unavailable for a world without hydrology; "
            "use --water none, or create a project with --hydrology hierarchical"
        )


@dataclass(frozen=True)
class MajorWater:
    """Features chosen for presentation; every collection is in canonical order."""

    features: tuple[WaterFeature, ...]  # drawn water plus the terminal basins it drains to
    footprints: tuple[WaterFootprint, ...]  # sea and selected lake polygons
    # River segments through filtered lakes: (selected outlet channel, lake, segments).
    crossings: tuple[tuple[str, str, tuple], ...]
    links: tuple[tuple[str, str], ...]  # (upstream, downstream) among all physical features
    omitted: tuple[tuple[str, int], ...]  # physical water filtered out, counted by kind


def _lake_links(base: WorldBackbone, lake: WaterFeature) -> list[tuple[str, tuple]]:
    """(cell, segment) for every drainage link between two cells of one lake."""
    position = dict(zip(lake.nodes, lake.geometry, strict=True))
    index = {cell_id: i for i, cell_id in enumerate(base.mesh.cell_ids)}
    links = []
    for node in lake.nodes:
        target = base.drainage.targets[index[node]] if node in index else -1
        below = base.mesh.cell_ids[target] if target >= 0 else None
        if below in position:
            links.append((node, (position[node], position[below])))
    return links


def river_thresholds(base: WorldBackbone) -> dict[str, float]:
    """Drainage areas in m2 that the saved cell counts mean on this backbone."""
    settings = base.settings
    cell = float(base.mesh.areas_m2.mean())
    river = max(settings.min_river_area_m2, settings.major_river_cells * cell)
    return {
        "major_river_drainage_area_m2": river,
        # Not scaled with the floor: on 4 and 8 km worlds that would hide every river. A mouth
        # drains at least as much as any reach above it, so the river threshold is its minimum.
        "major_system_drainage_area_m2": max(river, settings.major_system_cells * cell),
        # Stems stay the same multiple of a river when the floor binds, or all would be stems.
        "main_stem_drainage_area_m2": river * settings.main_stem_cells / settings.major_river_cells,
    }


def _mouth_areas(base: WorldBackbone) -> dict[str, float]:
    """For every backbone cell, the drainage area where its river system ends."""
    drainage = base.drainage
    mouth = drainage.accumulation_m2.copy()
    for i in np.argsort(drainage.rank):  # receivers before their tributaries
        target = drainage.targets[i]
        if target >= 0 and not drainage.sea[target]:
            mouth[i] = mouth[target]
    return dict(zip(base.mesh.cell_ids, mouth.tolist(), strict=True))


def physical_features(base: WorldBackbone, cells: tuple) -> dict[str, WaterFeature]:
    """Backbone water by ID; a lake has the area of its saved outline, as a finer lake does."""
    outlines = {}
    for cell in cells:
        for shape in cell.footprints:
            if shape.kind == "lake":
                area = polygon_area(base, shape.vertices)
                outlines[shape.feature_id] = outlines.get(shape.feature_id, 0.0) + area
    return {
        f.feature_id: replace(f, area_m2=outlines.get(f.feature_id, 0.0)) if f.kind == "lake" else f
        for cell in cells
        for f in cell.inherited
    }


def major_water(world: WorldDefinition) -> MajorWater:
    """Select the sea, large lakes and the rivers of large river systems by saved thresholds."""
    check_overview_water(world, "major")
    base, cells = water_model(world)
    settings = world.hydrology
    physical = physical_features(base, cells)
    limits, mouths = river_thresholds(base), _mouth_areas(base)
    river_area = limits["major_river_drainage_area_m2"]
    system_area = limits["major_system_drainage_area_m2"]
    chosen, omitted = set(), {"lake": 0, "river": 0}
    for key, feature in sorted(physical.items()):
        if feature.kind == "sea":
            chosen.add(key)
        elif feature.kind == "lake":
            if feature.area_m2 >= settings.major_lake_area_m2:
                chosen.add(key)
            else:
                omitted["lake"] += 1
        elif feature.kind in _CHANNELS and feature.width_m > 0:
            # A channel starts at its backbone cell, which names its river system.
            if feature.area_m2 >= river_area and mouths[feature.nodes[0]] >= system_area:
                chosen.add(key)
            else:
                omitted["river"] += 1
    # A lake's outlet channel carries its lake's downstream, so it sits between the two.
    links = {(key, other) for key, f in physical.items() for other in f.downstream_ids}
    links |= {
        (key, f.outlet_feature_id)
        for key, f in physical.items()
        if getattr(f, "outlet_feature_id", None)
    }
    chosen |= {
        other for key, other in links if key in chosen and physical[other].kind == "terminal-basin"
    }

    index = {cell_id: i for i, cell_id in enumerate(base.mesh.cell_ids)}
    drainage = base.drainage
    crossings = []
    for key, lake in sorted(physical.items()):
        outlet = getattr(lake, "outlet_feature_id", None)
        if lake.kind != "lake" or key in chosen or outlet not in chosen:
            continue
        segments = tuple(
            segment
            for node, segment in _lake_links(base, lake)
            if drainage.accumulation_m2[index[node]] >= river_area
        )
        crossings.append((outlet, key, segments))

    footprints = {
        (s.feature_id, s.parent_id, s.vertices): s
        for cell in cells
        for s in cell.footprints
        if s.feature_id in chosen
    }
    return MajorWater(
        tuple(physical[key] for key in sorted(chosen)),
        tuple(footprints[key] for key in sorted(footprints)),
        tuple(crossings),
        tuple(sorted(links)),
        tuple(sorted(omitted.items())),
    )


def _directions(points: NDArray) -> NDArray:
    lon, lat = np.deg2rad(points).T
    return np.stack((np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)), axis=-1)


def _lonlat(vectors: NDArray) -> NDArray:
    x, y, z = vectors.T
    lat = np.rad2deg(np.arctan2(z, np.hypot(x, y)))
    lon = (np.rad2deg(np.arctan2(y, x)) + 180) % 360 - 180
    return np.stack((np.where(abs(lat) == 90, 0.0, lon), lat), axis=-1)


def _steps(count: NDArray) -> tuple[NDArray, NDArray]:
    """For count[i] + 1 points on segment i: the segment of each point and its fraction."""
    segment = np.repeat(np.arange(len(count)), count + 1)
    step = np.arange(len(segment)) - np.repeat(np.cumsum(count + 1) - count - 1, count + 1)
    return segment, step / np.maximum(count[segment], 1)


def _tolerance_m(world: WorldDefinition) -> float:
    """A symbol needs no more than a small part of a pixel."""
    rows, _ = overview_shape(world)
    height = math.pi * world.radius_m if world.geometry == "sphere" else world.height_m
    return height / rows / 16


def _placed(world: WorldDefinition, moved: Displacement, segments: list[tuple]) -> NDArray:
    """Where carrier (start, end) segments lie in the world: subdivided, then displaced back."""
    ends = np.asarray(segments, dtype=float)
    start, end = moved.points(*ends[:, 0].T), moved.points(*ends[:, 1].T)
    step = end - start
    if world.geometry == "flat" and world.boundary == "wrap_x":
        step[:, 0] -= np.rint(step[:, 0] / world.width_m) * world.width_m
    pieces = np.where((step != 0).any(axis=1), _PIECES, 1)  # a symbol at a node is one point
    segment, t = _steps(pieces)
    points = start[segment] + t[:, None] * step[segment]
    if world.geometry == "sphere":
        points /= np.sqrt((points * points).sum(axis=1))[:, None]
    elif world.boundary == "wrap_x":
        points[:, 0] %= world.width_m
    positions = np.stack(moved.positions(moved.real(points, _tolerance_m(world))), axis=1)
    joined = np.flatnonzero(segment[1:] == segment[:-1])
    return np.stack((positions[joined], positions[joined + 1]), axis=1)


def _line_pixels(world: WorldDefinition, segments: NDArray) -> tuple[NDArray, NDArray]:
    """Rows and columns of an 8-connected line along each (start, end) world segment."""
    rows, columns = overview_shape(world)
    start, end = segments[:, 0], segments[:, 1]
    if world.geometry == "sphere":
        a, b = _directions(start), _directions(end)
        angle = np.arccos(np.clip((a * b).sum(axis=1), -1, 1))
        segment, t = _steps(np.ceil(angle / (np.pi / rows) * _SUBSTEPS).astype(np.int64) + 1)
        lon, lat = _lonlat(a[segment] * (1 - t[:, None]) + b[segment] * t[:, None]).T
        u, v = (lon + 180) / 360 * columns, (90 - lat) / 180 * rows
    else:
        scale = np.array((columns / world.width_m, rows / world.height_m))
        step = end - start
        if world.boundary == "wrap_x":
            step[:, 0] -= np.rint(step[:, 0] / world.width_m) * world.width_m
        length = abs(step * scale).max(axis=1)
        segment, t = _steps(np.ceil(length * _SUBSTEPS).astype(np.int64) + 1)
        u, v = ((start[segment] + t[:, None] * step[segment]) * scale).T
    column, row = np.floor(u).astype(np.int64), np.floor(v).astype(np.int64)
    wraps = world.geometry == "sphere" or world.boundary == "wrap_x"

    # Join consecutive samples in image space, the short way round the wrapped columns.
    joined = np.flatnonzero(segment[1:] == segment[:-1])
    across, down = column[joined + 1] - column[joined], row[joined + 1] - row[joined]
    if wraps:
        across -= np.rint(across / columns).astype(np.int64) * columns
    pair, t = _steps(np.maximum(abs(across), abs(down)))
    column = np.rint(column[joined][pair] + t * across[pair]).astype(np.int64)
    row = np.rint(row[joined][pair] + t * down[pair]).astype(np.int64)
    column = column % columns if wraps else np.clip(column, 0, columns - 1)
    return np.clip(row, 0, rows - 1), column


def overview_water_raster(world: WorldDefinition, major: MajorWater) -> NDArray[np.uint8]:
    """Categories (0 dry, 1 sea, 2 lake, 3 river) on the overview lattice, sea > lake > river."""
    rows = overview_shape(world)[0]
    base, cells = water_model(world)
    shown = {f.feature_id for f in major.features}
    cells = tuple(
        replace(
            cell,
            inherited=tuple(f for f in cell.inherited if f.feature_id in shown),
            footprints=tuple(s for s in cell.footprints if s.feature_id in shown),
        )
        for cell in cells
    )
    first, second = sample_positions(world, 0, rows)
    # Physical footprint at pixel centres; the symbols below make subpixel water visible.
    conditioner = WaterConditioner(base, cells=cells)
    water = conditioner.sample(first, second)[0]
    draw_major_water(world, major, water)
    return water


def draw_major_water(world: WorldDefinition, major: MajorWater, water: NDArray[np.uint8]) -> None:
    """Add the symbols of subpixel water to a category raster of the overview, in place."""
    base = water_model(world)[0]
    moved = base.displacement

    # A pixel at every sea and lake node, lakes also joined along their drainage links.
    for code, kind in ((_SEA, "sea"), (_LAKE, "lake")):
        symbols = []
        for feature in major.features:
            if feature.kind == kind:
                symbols += [(point, point) for point in feature.geometry]
                if kind == "lake":
                    symbols += [segment for _, segment in _lake_links(base, feature)]
        if symbols:
            row, column = _line_pixels(world, _placed(world, moved, symbols))
            below = (water[row, column] == 0) | (water[row, column] > code)  # precedence
            water[row[below], column[below]] = code

    segments = [
        pair
        for f in major.features
        if f.kind in _CHANNELS
        for pair in zip(f.geometry[:-1], f.geometry[1:], strict=True)
    ]
    segments += [pair for _, _, crossing in major.crossings for pair in crossing]
    _draw_rivers(world, moved, water, segments)
    stem_area = river_thresholds(base)["main_stem_drainage_area_m2"]
    stems = _main_stem_segments(base, major, stem_area)
    _draw_rivers(world, moved, water, stems, _STEM_OFFSETS)


def _main_stem_segments(base: WorldBackbone, major: MajorWater, area: float) -> list[tuple]:
    """Shown channel segments, also through filtered lakes, that drain at least `area`."""
    segments = [
        pair
        for f in major.features
        if f.kind in _CHANNELS and f.area_m2 >= area
        for pair in zip(f.geometry[:-1], f.geometry[1:], strict=True)
    ]
    index = {cell_id: i for i, cell_id in enumerate(base.mesh.cell_ids)}
    lakes = {f.feature_id: f for f in base.features if f.kind == "lake"}
    for _, key, _ in major.crossings:
        segments += [
            segment
            for node, segment in _lake_links(base, lakes[key])
            if base.drainage.accumulation_m2[index[node]] >= area
        ]
    return segments


def _draw_rivers(
    world: WorldDefinition,
    moved: Displacement,
    water: NDArray[np.uint8],
    segments: list[tuple],
    offsets: tuple[tuple[int, int], ...] = ((0, 0),),
) -> None:
    """Colour dry pixels along each segment, so a symbol never covers sea or lake."""
    if not segments:
        return
    rows, columns = water.shape
    wraps = world.geometry == "sphere" or world.boundary == "wrap_x"
    row, column = _line_pixels(world, _placed(world, moved, segments))
    for down, across in offsets:
        r = np.minimum(row + down, rows - 1)
        c = (column + across) % columns if wraps else np.minimum(column + across, columns - 1)
        dry = water[r, c] == 0
        water[r[dry], c[dry]] = _RIVER


def overview_water_preview(
    pixels: NDArray[np.uint16], water: NDArray[np.uint8]
) -> NDArray[np.uint8]:
    """RGB overlay: grayscale terrain height with blue water."""
    shade = ((pixels.astype(np.uint32) + 128) // 257).astype(np.uint8)
    image = np.repeat(shade[..., None], 3, axis=2)
    for code, colour in COLOURS.items():
        image[water == code] = colour
    return image


def _presentation(world: WorldDefinition, major: MajorWater) -> dict:
    settings = world.hydrology
    base, _ = water_model(world)
    return {
        "legend": LEGEND,
        "precedence": "sea over lake over river",
        "thresholds": {
            "major_river_cells": settings.major_river_cells,
            "major_system_cells": settings.major_system_cells,
            "main_stem_cells": settings.main_stem_cells,
            "mean_backbone_cell_area_m2": float(base.mesh.areas_m2.mean()),
            **river_thresholds(base),
            "river": (
                "drains at least major_river_drainage_area_m2 in a system whose mouth drains at "
                "least major_system_drainage_area_m2"
            ),
            "major_lake_area_m2": settings.major_lake_area_m2,
            "sea": "every modelled sea",
        },
        "generalisation": {
            "sampling": "physical footprints at overview pixel centres, plus symbols",
            "river_display_width": "at least one overview pixel, 8-connected",
            "main_stem_display_width": (
                "two overview pixels at or above main_stem_drainage_area_m2, never over sea or lake"
            ),
            "sea_display_size": "at least one overview pixel at each backbone node",
            "lake_display_size": (
                "at least one overview pixel at each backbone node, joined along drainage links"
            ),
            "physical_width_field": "width_m is modelled; display width is symbolic, not physical",
            "pixel_meaning": "categorical depiction, not fractional water coverage",
        },
        "omitted_by_presentation": dict(major.omitted),
        "exact_global_drainage": False,
    }


def _outlines(rings: list, sphere: bool) -> list[NDArray]:
    """The boundary rings of convex facets that meet along whole edges; shared edges cancel."""
    edges: Counter = Counter()
    sizes: dict = {}
    for i, ring in enumerate(rings):
        sizes.setdefault(len(ring), []).append(i)
    turns, rounded = [None] * len(rings), [None] * len(rings)
    for same in sizes.values():  # rings of one size at once: per-ring numpy calls are slow
        stack = np.stack([rings[i] for i in same])
        following = np.roll(stack, -1, axis=1)
        if sphere:
            normals = np.cross(stack, following).sum(axis=1)
            turn = [a @ b for a, b in zip(normals, stack.sum(axis=1), strict=True)]
        else:  # twice the signed area
            turn = stack[..., 0] * following[..., 1] - following[..., 0] * stack[..., 1]
            turn = turn.sum(axis=1)
        for i, t, ring in zip(
            same, turn, np.round(stack, 12 if sphere else 6).tolist(), strict=True
        ):
            turns[i], rounded[i] = t, ring
    for turn, ring in zip(turns, rounded, strict=True):
        keys = [tuple(vertex) for vertex in ring]
        if turn < 0:
            keys.reverse()
        for a, b in zip(keys, keys[1:] + keys[:1], strict=True):
            if edges[b, a]:
                edges[b, a] -= 1
            elif a != b:
                edges[a, b] += 1
    after: dict = {}
    for a, b in sorted(+edges, reverse=True):
        after.setdefault(a, []).extend([b] * edges[a, b])
    outlines = []
    for start in sorted(after):
        while after[start]:
            ring, vertex = [start], after[start].pop()
            while vertex != start:  # as many edges leave every vertex as enter it
                ring.append(vertex)
                vertex = after[vertex].pop()
            outlines.append(np.asarray(ring, dtype=float))
    return outlines


def geometry_tolerance_m(world: WorldDefinition) -> float:
    """How far a line of water.json may lie from the water it outlines: a quarter overview pixel."""
    return 4 * _tolerance_m(world)


def _follow(
    world: WorldDefinition,
    moved: Displacement,
    start: NDArray,
    end: NDArray,
    tolerance: float,
) -> tuple:
    """World positions along carrier segments (n, 2 or 3), close enough to their true courses.

    Returns the segment of every point, its fraction of the segment and its carrier-to-world
    image, ordered along the segments. A piece is halved until the image of its middle is within
    a third of the tolerance of its chord (half still left some lines 5% over it) and it is shorter
    than half of every wavelength that matters.
    """
    sphere = world.geometry == "sphere"
    wraps = not sphere and world.boundary == "wrap_x"
    scale = world.radius_m if sphere else 1.0
    step = end - start
    if wraps:
        step[:, 0] -= np.rint(step[:, 0] / world.width_m) * world.width_m
    waves = [length for length, _ in moved.octaves if moved.amplitude_m(length) > tolerance / 2]
    longest = min(waves) / 2 if waves else math.inf

    def placed(segment: NDArray, t: NDArray) -> NDArray:
        points = start[segment] + t[:, None] * step[segment]
        if sphere:
            points /= np.sqrt((points * points).sum(axis=1))[:, None]
        elif wraps:
            points[:, 0] %= world.width_m
        return moved.real(points, tolerance / 8)

    def shortest(delta: NDArray) -> NDArray:
        if wraps:
            delta[:, 0] -= np.rint(delta[:, 0] / world.width_m) * world.width_m
        return delta

    pieces = np.maximum(1, np.ceil(np.linalg.norm(step, axis=1) * scale / longest)).astype(int)
    segment, t = _steps(pieces)
    images = placed(segment, t)
    fresh = segment[1:] == segment[:-1]  # pieces still to be checked
    while fresh.any():
        left = np.flatnonzero(fresh)
        middle = (t[left] + t[left + 1]) / 2
        image = placed(segment[left], middle)
        chord = shortest(images[left + 1] - images[left])
        offset = shortest(image - images[left])
        along = (offset * chord).sum(axis=1) / np.maximum((chord * chord).sum(axis=1), 1e-300)
        foot = images[left] + np.clip(along, 0, 1)[:, None] * chord
        if sphere:
            foot /= np.sqrt((foot * foot).sum(axis=1))[:, None]
        far = np.linalg.norm(shortest(image - foot), axis=1) * scale > tolerance / 3
        far &= np.linalg.norm(chord, axis=1) * scale > tolerance / 4
        if not far.any():
            break
        at = left[far] + 1
        segment = np.insert(segment, at, segment[left[far]])
        t = np.insert(t, at, middle[far])
        images = np.insert(images, at, image[far], axis=0)
        new = at + np.arange(len(at))
        fresh = np.zeros(len(t) - 1, dtype=bool)
        fresh[new - 1] = fresh[new] = True
    return segment, t, images


def _exported(
    world: WorldDefinition, moved: Displacement, paths: list, tolerance: float | None = None
) -> list[tuple]:
    """Each carrier path (k, 2 or 3) as its output positions and their place along its segments.

    `tolerance` is metres in the world; by default that of the major-water overview.
    """
    if not paths:
        return []
    start = np.concatenate([path[:-1] for path in paths])
    end = np.concatenate([path[1:] for path in paths])
    if tolerance is None:
        tolerance = geometry_tolerance_m(world)
    segment, t, images = _follow(world, moved, start, end, tolerance)
    first = np.concatenate(([0], np.cumsum([len(path) - 1 for path in paths])))
    edges = np.searchsorted(segment, first)
    result = []
    for number in range(len(paths)):
        own = slice(edges[number], edges[number + 1])
        along = segment[own] - first[number] + t[own]
        keep = np.concatenate(([True], np.diff(along) > 0))  # joints appear once
        points = images[own][keep]
        if world.geometry == "sphere":
            points = _lonlat(points)
        elif world.boundary == "wrap_x":  # continuous along the path, so it may leave the world
            points[:, 0] = np.unwrap(points[:, 0], period=world.width_m)
        result.append((points, along[keep]))
    return result


def _wrap_rule(world: WorldDefinition) -> str:
    if world.geometry == "sphere":
        return "longitude stays in [-180, 180) and jumps at the antimeridian; take the short arc"
    if world.boundary == "wrap_x":
        return "x is continuous along a ring or line and may leave the world; wrap it"
    return "no coordinate wraps"


def overview_water_document(world: WorldDefinition, major: MajorWater) -> dict:
    """The water.json payload: canonical features in world coordinates and SI units."""
    base, _ = water_model(world)
    shown = {f.feature_id for f in major.features}
    crossings = {
        outlet: [{"lake_id": lake, "line": line} for line in lines]
        for outlet, lake, lines in major.crossings
    }
    moved = base.displacement
    sphere = world.geometry == "sphere"
    size = 3 if sphere else 2
    facets = {}
    for shape in major.footprints:
        facets.setdefault(shape.feature_id, []).append(np.asarray(shape.vertices)[:, :size])

    def carried(line: tuple) -> NDArray:
        points = moved.points(*np.asarray(line, dtype=float).T)
        return points if len(points) > 1 else points[[0, 0]]  # a terminal basin is one point

    rings = [(key, ring) for key in sorted(facets) for ring in _outlines(facets[key], sphere)]
    channels = [f for f in major.features if f.kind not in ("sea", "lake") and f.geometry]
    paths = [np.vstack((ring, ring[:1])) for _, ring in rings]
    paths += [carried(f.geometry) for f in channels]
    paths += [carried(line) for _, _, lines in major.crossings for line in lines]
    placed = iter(_exported(world, moved, paths))
    polygons = {}
    for key, _ in rings:
        polygons.setdefault(key, []).append(next(placed)[0][:-1].tolist())
    courses = {}
    for feature in channels:
        points, along = next(placed)
        surface = np.interp(along, np.arange(len(feature.surface_m)), feature.surface_m)
        courses[feature.feature_id] = points.tolist(), surface.tolist()
    crossings = {}
    for outlet, lake, lines in major.crossings:
        for _ in lines:
            line = next(placed)[0].tolist()
            crossings.setdefault(outlet, []).append({"lake_id": lake, "line": line})
    total = sum(len(ring) for shapes in polygons.values() for ring in shapes)
    total += sum(len(line) for line, _ in courses.values())
    total += sum(len(entry["line"]) for entries in crossings.values() for entry in entries)
    if total > LIMITS["geometry_vertices"]:
        raise ValueError("water.json geometry exceeds the vertex budget")
    upstream, downstream = {}, {}
    for source, target in major.links:
        downstream.setdefault(source, []).append(target)
        upstream.setdefault(target, []).append(source)
    index = {cell_id: i for i, cell_id in enumerate(base.mesh.cell_ids)}

    features = []
    for feature in major.features:
        key, kind = feature.feature_id, feature.kind
        record = {"id": key, "kind": kind}
        for name, others in (("upstream", upstream), ("downstream", downstream)):
            outlet = getattr(feature, "outlet_feature_id", None)
            # The outlet channel has its own field; downstream_ids stay as the model records them.
            ids = [
                other for other in others.get(key, []) if name != "downstream" or other != outlet
            ]
            record[f"{name}_ids"] = [other for other in ids if other in shown]
            record[f"omitted_{name}_ids"] = [other for other in ids if other not in shown]
        if kind in ("sea", "lake"):
            record["polygons"] = polygons.get(key, [])
            record["surface_m"] = feature.surface_m[0]
            record["area_m2"] = feature.area_m2
            if kind == "lake":
                spill = min(feature.nodes, key=lambda node: base.drainage.rank[index[node]])
                record["drainage_area_m2"] = float(base.drainage.accumulation_m2[index[spill]])
                outlet = getattr(feature, "outlet_feature_id", None)
                record["outlet_id"] = outlet if outlet in shown else None
                record["omitted_outlet_id"] = None if outlet in shown else outlet
        else:
            record["line"], record["node_surface_m"] = courses.get(key, ([], []))
            record["drainage_area_m2"] = feature.area_m2
            record["width_m"] = feature.width_m
            if crossings.get(key):
                record["lines_through_omitted_lake"] = crossings[key]
        features.append(record)

    return {
        "format": "major-water-overview-v2",
        "world_id": world.world_id,
        "seed": world.seed,
        "generator_version": world.generator_version,
        "model": world.hydrology.model,
        "model_id": world.hydrology.model_id(world),
        "parameters": world.hydrology.to_dict(),
        "units": {
            "position": "[longitude, latitude] degrees" if sphere else "[x, y] metres",
            "width_and_elevation": "metres",
            "area": "square metres",
        },
        "edges": "great-circle arcs" if sphere else "straight",
        "polygons_rule": "outline rings, even-odd: a ring inside another one bounds a hole",
        "wrap_rule": _wrap_rule(world),
        "geometry_tolerance_m": geometry_tolerance_m(world),
        "drainage": "model-estimated areas, not exact metre-scale catchments",
        "status": "estimated and generalised major water",
        **_presentation(world, major),
        "features": features,
    }


def overview_water_metadata(world: WorldDefinition, major: MajorWater, metadata: dict) -> dict:
    """Turn terrain-only overview metadata into that of the major-water variant."""
    water = metadata["water"] | {
        "status": "included: generalised major water",
        "coverage": "whole world: major features of the backbone network",
        "unresolved_detail": (
            "water below the presentation thresholds is omitted from this image, not absent; "
            + metadata["water"]["unresolved_detail"]
        ),
        "layers": ["water.png", "water.json", "water-preview.png"],
        **_presentation(world, major),
    }
    omitted = [layer for layer in metadata["omitted_layers"] if layer != "water"]
    return metadata | {"water": water, "omitted_layers": omitted}
