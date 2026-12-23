"""One-metre water layers of a saved world's region; no I/O.

Categories come out of the pass that lowers the region's terrain, and features from the same
water query, so water.png, water.json and the heightmap describe one evaluation.
"""

import math
from dataclasses import asdict

import numpy as np
from numpy.typing import NDArray

from pixel_world.conditioning import _closest, _directions, _unit, water_model
from pixel_world.coordinates import _basis
from pixel_world.displacement import Displacement
from pixel_world.regional import Region, _positions, generate_region
from pixel_world.water_refinement import MIN_HALF_M, RefinedWater
from pixel_world.world import WorldDefinition
from pixel_world.world_overview_water import COLOURS, LEGEND, _exported
from pixel_world.world_water import LIMITS, WaterFeature, backbone_layout

GEOMETRY_TOLERANCE_M = 1.0  # how far water.json outlines may lie from the water of water.png
LAYERS = ("water.png", "water.json", "water-preview.png")


def check_region_water(world: WorldDefinition, water: str) -> str:
    """Resolve auto, and reject unsupported requests before any generation or write."""
    enabled = world.hydrology.model != "none"
    if water == "auto":
        return "detailed" if enabled else "none"
    if water not in ("none", "detailed"):
        raise ValueError(
            f"regional water {water!r} is unavailable; use auto, none or detailed "
            "(major is overview-only; exact global drainage is not supported)"
        )
    if water == "detailed" and not enabled:
        raise ValueError(
            "regional water 'detailed' is unavailable for a world without hydrology; "
            "use --water none, or create a project with --hydrology hierarchical"
        )
    return water


def _spans_m(world: WorldDefinition) -> dict:
    """Cell spans of the source graph and of its finest refinement."""
    layout = backbone_layout(world, world.hydrology)
    if world.geometry == "sphere":
        span = 2 * world.radius_m / layout.columns
    else:
        span = max(world.width_m / layout.columns, world.height_m / layout.rows)
    return {
        "backbone_cell_span_m": span,
        "refinement_depth": layout.depth,
        "resolution_m": span / 4**layout.depth,
    }


def region_water_preview(
    pixels: NDArray[np.uint16], category: NDArray[np.uint8]
) -> NDArray[np.uint8]:
    """RGB presentation: this region's own relief in grey with blue water.

    A few hundred metres hold little of the world's height range, so the grey is a north-west
    hillshade and a height ramp, both stretched to the region. It is not a height encoding.
    """
    height = pixels.astype(float)
    low, high = np.percentile(height, (1, 99))
    ramp = np.clip((height - low) / max(high - low, 1), 0, 1)
    pad = np.pad(height, 1, mode="edge")
    east = (pad[1:-1, 2:] - pad[1:-1, :-2]) / 2
    south = (pad[2:, 1:-1] - pad[:-2, 1:-1]) / 2
    steep = max(float(np.percentile(np.hypot(east, south), 90)), 1.0)
    east, south = east / steep, south / steep
    light = (east + south + 1) / np.sqrt(3 * (east**2 + south**2 + 1))
    shade = np.rint(40 + 90 * ramp + 120 * np.clip(light, 0, 1)).astype(np.uint8)
    image = np.repeat(shade[..., None], 3, axis=2)
    for code, colour in COLOURS.items():
        image[category == code] = colour
    return image


def region_water_metadata(world: WorldDefinition, metadata: dict) -> dict:
    """Turn terrain-only region metadata into that of a detailed water export."""
    water = metadata["water"] | {
        "status": "included: detailed water",
        "coverage": "modelled water features intersecting this region",
        "layers": list(LAYERS),
        "legend": LEGEND,
        "precedence": "sea over lake over river",
        "sampling": (
            "physical footprints at one-metre pixel centres; no display symbols; "
            f"a river is wet at least {MIN_HALF_M} m either side of its course"
        ),
        "units": (
            "positions as in water.json; modelled widths, elevations and distances in metres"
        ),
        **_spans_m(world),
        "omitted_by_presentation": {},
        "dry_connections": (
            "a lake outlet below min_river_area_m2 is not water; water.json records it"
        ),
    }
    omitted = [layer for layer in metadata["omitted_layers"] if layer != "water"]
    return metadata | {"water": water, "omitted_layers": omitted}


def generate_region_water(
    world: WorldDefinition, region: Region
) -> tuple[NDArray[np.uint16], NDArray[np.uint8], RefinedWater]:
    """Terrain, aligned categories (0 dry, 1 sea, 2 lake, 3 river) and the water behind both."""
    category = np.zeros((region.height, region.width), dtype=np.uint8)
    used = []

    def observe(water: RefinedWater, start: int, rows: NDArray) -> None:
        category[start : start + len(rows)] = rows
        used[:] = [water]

    pixels = generate_region(world, region, observe=observe)
    return pixels, category, used[0]


def _output_positions(world: WorldDefinition, moved: Displacement, paths: list) -> list[tuple]:
    """World positions of carrier paths and each position's place along its path's segments.

    The only conversion from model geometry to output coordinates.
    """
    digits = 8 if world.geometry == "sphere" else 3  # about a millimetre
    placed = _exported(world, moved, paths, GEOMETRY_TOLERANCE_M)
    return [(np.round(points, digits), along) for points, along in placed]


def _carried(moved: Displacement, geometry: tuple) -> NDArray:
    """Saved (x, y) or (lon, lat) nodes as carrier points; a single node is a path of no length."""
    points = moved.points(*np.asarray(geometry, dtype=float).T)
    return points if len(points) > 1 else points[[0, 0]]


def _capsule(world: WorldDefinition, a: NDArray, b: NDArray, half: float) -> NDArray:
    """Closed carrier ring of everything within half metres of segment ab."""
    step = b - a
    if world.geometry == "flat":
        if world.boundary == "wrap_x":
            step[0] -= np.rint(step[0] / world.width_m) * world.width_m
        b = a + step
        length = np.hypot(*step)
        ahead = step / length if length else np.array((1.0, 0.0))
        left = np.array((-ahead[1], ahead[0]))
        frames = (a, left, ahead), (b, left, ahead)
        angle = half
    else:
        angle = half / world.radius_m
        left = np.cross(a, b)
        if not left.any():
            left = np.cross(a, (0.0, 0.0, 1.0) if abs(a[2]) < 0.9 else (1.0, 0.0, 0.0))
        left = _unit(left)
        frames = (a, left, np.cross(left, a)), (b, left, np.cross(left, b))
    # Pieces whose chords stay within a quarter of the tolerance of the round end.
    pieces = math.ceil(math.pi / (2 * math.acos(max(1 - GEOMETRY_TOLERANCE_M / 4 / half, 0))))
    turn = np.linspace(0, math.pi, max(pieces, 4) + 1)[:, None]
    ring = []
    for (centre, side, forward), sign in zip(frames[::-1], (1, -1), strict=True):
        offset = sign * (np.cos(turn) * side + np.sin(turn) * forward)
        if world.geometry == "flat":
            ring.append(centre + half * offset)
        else:
            ring.append(math.cos(angle) * centre + math.sin(angle) * offset)
    ring = np.concatenate(ring)
    return np.concatenate((ring, ring[:1]))


def _window(world: WorldDefinition, region: Region, moved: Displacement) -> tuple:
    """Carrier box holding the whole region: low and high corners, padded.

    The displacement is a homeomorphism, so the image of the boundary bounds the image of the
    region. Used only to skip shapes that cannot meet it, before the costly densification.
    """
    x = region.x_m + np.arange(region.width + 1, dtype=float)
    y = region.y_m + np.arange(region.height + 1, dtype=float)
    edge_x = np.concatenate((x, x, np.full(len(y), x[0]), np.full(len(y), x[-1])))
    edge_y = np.concatenate((np.full(len(x), y[0]), np.full(len(x), y[-1]), y, y))
    points = moved.carrier(*_positions(world, region, edge_x, edge_y))
    pad = 8.0  # metres: between the boundary samples, and the minimum wet width
    if world.geometry == "sphere":
        low, high = points.min(axis=0), points.max(axis=0)
        pad += world.radius_m * float(((high - low) ** 2).sum()) / 8  # the cap bulges
        return low - pad / world.radius_m, high + pad / world.radius_m
    if world.boundary == "wrap_x":
        middle = region.x_m + region.width / 2
        points[:, 0] -= np.rint((points[:, 0] - middle) / world.width_m) * world.width_m
    return points.min(axis=0) - pad, points.max(axis=0) + pad


def _near(world: WorldDefinition, window: tuple, path: NDArray, reach_m: float = 0.0) -> bool:
    """Whether a carrier segment or ring can come within reach_m of the window."""
    path = np.array(path)
    wraps = world.geometry == "flat" and world.boundary == "wrap_x"
    if wraps:
        step = np.diff(path[:, 0])
        step -= np.rint(step / world.width_m) * world.width_m
        path[1:, 0] = path[0, 0] + np.cumsum(step)
    low, high = path.min(axis=0), path.max(axis=0)
    if world.geometry == "sphere":
        bulge = float(((high - low) ** 2).sum()) / 8
        reach = reach_m / world.radius_m + bulge
    else:
        reach = reach_m
    low, high = low - reach, high + reach
    if wraps:  # any whole turn may bring it over the window
        first = math.ceil((window[0][0] - high[0]) / world.width_m)
        if first > math.floor((window[1][0] - low[0]) / world.width_m):
            return False
        low, high = low[1:], high[1:]
        window = window[0][1:], window[1][1:]
    return bool((low <= window[1]).all() and (high >= window[0]).all())


def _segments(
    world: WorldDefinition, region: Region, positions: NDArray, closed: bool
) -> tuple[NDArray, NDArray]:
    """Start and end of every piece of a line or ring, in the region's grid metres.

    Pieces are taken as straight there: densified geometry has none long enough to bend.
    """
    points = np.array(positions, dtype=float)
    if closed or len(points) == 1:
        points = np.concatenate((points, points[:1]))
    if world.geometry == "flat":
        if world.boundary == "wrap_x":
            step = np.diff(points[:, 0])
            step -= np.rint(step / world.width_m) * world.width_m
            points[1:, 0] = points[0, 0] + np.cumsum(step)
        return points[:-1], points[1:]
    vectors = _directions(points[:, 0], points[:, 1])
    origin, east, north = map(np.asarray, _basis(region.anchor_lon, region.anchor_lat))
    cosine, x, y = vectors @ origin, vectors @ east, -(vectors @ north)
    flat = np.hypot(x, y)
    scale = world.radius_m * np.arctan2(flat, cosine) / np.where(flat > 0, flat, 1)
    grid = np.stack((x * scale, y * scale), axis=-1)
    near = (cosine[:-1] > 0) | (cosine[1:] > 0)  # the far hemisphere folds over the region
    return grid[:-1][near], grid[1:][near]


def _locate(
    world: WorldDefinition,
    region: Region,
    positions: NDArray,
    buffer: float = 0.0,
    *,
    closed: bool = False,
) -> tuple[bool, bool]:
    """Whether a line (widened by buffer) or polygon meets the region, and leaves it."""
    start, end = _segments(world, region, positions, closed)
    low = np.array((region.x_m, region.y_m), dtype=float)
    high = low + (region.width, region.height)
    corners = np.array((low, (high[0], low[1]), high, (low[0], high[1])))
    if not len(start):
        return False, True
    shifts = (0.0,)
    if world.geometry == "flat" and world.boundary == "wrap_x":
        # Every whole turn that can bring the shape over the region.
        x = np.concatenate((start[:, 0], end[:, 0]))
        first = math.ceil((low[0] - buffer - x.max()) / world.width_m)
        last = math.floor((high[0] + buffer - x.min()) / world.width_m)
        shifts = tuple(turn * world.width_m for turn in range(first, last + 1))
    for shift in shifts:
        a, b = start + (shift, 0.0), end + (shift, 0.0)
        if _meets(a, b, low, high, corners, buffer, closed):
            return True, bool(((a < low) | (a > high) | (b < low) | (b > high)).any())
    return False, True


def _meets(
    a: NDArray,
    b: NDArray,
    low: NDArray,
    high: NDArray,
    corners: NDArray,
    buffer: float,
    closed: bool,
) -> bool:
    """Whether segments ab, widened by buffer, or the polygon they close meet the rectangle."""
    if min(np.hypot(*(p - np.clip(p, low, high)).T).min() for p in (a, b)) <= buffer:
        return True
    if _closest(corners[None], a[:, None], b[:, None], None)[0].min() <= buffer:
        return True
    step, to = b - a, corners[None] - a[:, None]
    side = step[:, None, 0] * to[..., 1] - step[:, None, 1] * to[..., 0]
    overlap = ((np.minimum(a, b) <= high) & (np.maximum(a, b) >= low)).all(axis=1)
    if (overlap & ~(side > 0).all(axis=1) & ~(side < 0).all(axis=1)).any():
        return True
    if not closed:
        return False
    # No edge meets the rectangle: it is wholly inside the polygon or wholly outside.
    x, y = low
    spans = (a[:, 1] > y) != (b[:, 1] > y)
    a, b = a[spans], b[spans]
    at = a[:, 0] + (y - a[:, 1]) / (b[:, 1] - a[:, 1]) * (b[:, 0] - a[:, 0])
    return bool(np.count_nonzero(at > x) % 2)


def _wrap_rule(world: WorldDefinition) -> str:
    if world.geometry == "sphere":
        return "longitude stays in [-180, 180) and jumps at the antimeridian; take the short arc"
    if world.boundary == "wrap_x":
        return "x is continuous along a ring or line and may leave the world; wrap it"
    return "no coordinate wraps"


def region_water_document(world: WorldDefinition, region: Region, water: RefinedWater) -> dict:
    """The water.json payload: intersecting canonical features in world coordinates and SI units."""
    base, cells = water_model(world)
    backbone = {f.feature_id: f for cell in cells for f in cell.inherited}
    catalogue: dict[str, WaterFeature] = {f.feature_id: f for f in base.features}
    catalogue |= backbone | {f.feature_id: f for f in water.features}
    moved = Displacement(base)
    window = _window(world, region, moved)
    sphere = world.geometry == "sphere"

    # Collect the carrier paths that can meet the region, then place them all at once.
    paths, owners, clipped = [], [], set()
    for shape in water.footprints:
        vertices = np.asarray(shape.vertices, dtype=float)
        vertices = _unit(vertices[:, :3]) if sphere else vertices[:, :2]
        ring = np.concatenate((vertices, vertices[:1]))
        if _near(world, window, ring):
            paths.append(ring)
            owners.append((shape.feature_id, "polygons"))
        else:
            clipped.add(shape.feature_id)
    for key in sorted({f.feature_id for f in water.features}):
        feature = catalogue[key]
        if feature.kind in ("sea", "lake"):
            dry = getattr(feature, "outlet_geometry", ())
            if feature.kind == "lake" and dry and feature.outlet_feature_id is None:
                line = _carried(moved, dry)
                if any(_near(world, window, line[i : i + 2]) for i in range(len(line) - 1)):
                    paths.append(line)
                    owners.append((key, "dry_connection"))
            continue
        line = _carried(moved, feature.geometry)
        half = feature.width_m / 2
        near = [i for i in range(len(line) - 1) if _near(world, window, line[i : i + 2], half)]
        if not near:
            continue
        paths.append(line)
        owners.append((key, "line"))
        # Zero width is not water: a terminal basin or an unsized link.
        if half > 0 and feature.kind in ("river", "world-outlet"):
            for i in near:
                paths.append(_capsule(world, line[i], line[i + 1], half))
                owners.append((key, "banks"))

    polygons, banks, lines, dry_lines = {}, {}, {}, {}
    vertices_out = 0
    for (key, role), (points, along) in zip(
        owners, _output_positions(world, moved, paths), strict=True
    ):
        feature = catalogue[key]
        if role in ("polygons", "banks"):
            ring = points[:-1]
            inside, outside = _locate(world, region, ring, closed=True)
            if inside:
                (polygons if role == "polygons" else banks).setdefault(key, []).append(
                    ring.tolist()
                )
                vertices_out += len(ring)
            if outside:
                clipped.add(key)
            continue
        dry = role == "dry_connection"
        surface = feature.outlet_surface_m if dry else feature.surface_m
        surface = np.interp(along, np.arange(len(surface)), surface)
        if not dry and len(feature.geometry) == 1:
            points, surface = points[:1], surface[:1]
        buffer = 0.0 if dry else GEOMETRY_TOLERANCE_M + (MIN_HALF_M if feature.width_m else 0.0)
        meets, outside = _locate(world, region, points, buffer)
        (dry_lines if dry else lines)[key] = (points.tolist(), surface.tolist(), meets)
        if outside:
            clipped.add(key)
    vertices_out += sum(len(v[0]) for v in (*lines.values(), *dry_lines.values()))
    if vertices_out > LIMITS["geometry_vertices"]:
        raise ValueError("water.json geometry exceeds the vertex budget; export a smaller region")

    records = {}
    for key in sorted({f.feature_id for f in water.features} | set(polygons)):
        feature = catalogue[key]
        record = {"id": key, "kind": feature.kind}
        record["parent_id"] = getattr(feature, "parent_id", None)
        if feature.kind in ("sea", "lake"):
            record["polygons"] = polygons.get(key, [])
            record["surface_m"] = feature.surface_m[0]
            record["area_m2"] = feature.area_m2
            meets = key in polygons
            if feature.kind == "lake":
                outlet = getattr(feature, "outlet_feature_id", None)
                record["outlet_id"] = outlet
                record["drainage_area_m2"] = catalogue[outlet].area_m2 if outlet else None
                if key in dry_lines:
                    line, surface, crosses = dry_lines[key]
                    meets = meets or crosses
                    record["dry_connection"] = {"line": line, "node_surface_m": surface}
        elif key in lines:
            record["line"], record["node_surface_m"], meets = lines[key]
            record["banks"] = banks.get(key, [])
            record["width_m"] = feature.width_m
            record["drainage_area_m2"] = feature.area_m2
            meets = meets or key in banks
        else:
            continue
        if meets:
            records[key] = record | {"clipped": key in clipped}

    # Backbone tributaries are known from any region, finer ones only where they are listed. A sea
    # keeps the listed ones alone: an ocean collects thousands of backbone rivers.
    upstream = {}
    for source, feature in sorted(catalogue.items()):
        if source in records or source in backbone:
            outlet = getattr(feature, "outlet_feature_id", None)
            for target in {*feature.downstream_ids, outlet} & set(records):
                if source in records or records[target]["kind"] != "sea":
                    upstream.setdefault(target, []).append(source)
    for key, record in records.items():
        record["upstream_ids"] = upstream.get(key, [])
        record["downstream_ids"] = list(catalogue[key].downstream_ids)
        referenced = {*record["upstream_ids"], *record["downstream_ids"], record.get("outlet_id")}
        record["outside_region_ids"] = sorted(referenced - set(records) - {None})

    return {
        "format": "regional-water-v1",
        "world_id": world.world_id,
        "seed": world.seed,
        "generator_version": world.generator_version,
        "model": world.hydrology.model,
        "model_id": world.hydrology.model_id(world),
        "parameters": world.hydrology.to_dict(),
        "grid": asdict(region),
        **_spans_m(world),
        "units": {
            "position": "[longitude, latitude] degrees" if sphere else "[x, y] metres",
            "width_and_elevation": "metres; widths are modelled, banks give the footprint",
            "area": "square metres",
        },
        "edges": "great-circle arcs" if sphere else "straight",
        "wrap_rule": _wrap_rule(world),
        "polygons_rule": "each ring is wet inside; a feature is the union of its rings",
        "river_rule": "wet inside any banks ring, or within min_river_half_width_m of the line",
        "min_river_half_width_m": MIN_HALF_M,
        "width_rule": "width_m is the modelled width; banks hold the width in the world",
        "geometry_tolerance_m": GEOMETRY_TOLERANCE_M,
        "legend": LEGEND,
        "precedence": "sea over lake over river",
        "drainage": "model-estimated areas, not exact metre-scale catchments",
        "exact_global_drainage": False,
        "features": list(records.values()),
    }
