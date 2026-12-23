"""Task 6.1: a bounded, invertible, coordinate-keyed displacement of the water carrier."""

import itertools
from dataclasses import replace
from functools import cache

import numpy as np
import pytest

from pixel_world import conditioning, seeds, smoothing, water_refinement
from pixel_world.conditioning import WaterConditioner, water_model
from pixel_world.displacement import Displacement
from pixel_world.overview import generate_overview, overview_shape
from pixel_world.regional import Region, generate_region, water_windows
from pixel_world.seeds import step_rng
from pixel_world.smoothing import _limited
from pixel_world.water_refinement import WaterWindow, query_water
from pixel_world.world import HydrologyDefinition, WorldDefinition
from pixel_world.world_overview_water import major_water, overview_water_document
from pixel_world.world_water import generate_backbone, shore_height

SETTINGS = HydrologyDefinition(model="hierarchical-v1")
WORLDS = {
    "bounded": {"geometry": "flat", "width_m": 16000.0, "height_m": 16000.0},
    "wrap_x": {"geometry": "flat", "width_m": 16000.0, "height_m": 16000.0, "boundary": "wrap_x"},
    "sphere": {"geometry": "sphere", "radius_m": 20000.0},
}


def make(kind, seed=7, **changes):
    values = WORLDS[kind] | changes
    return WorldDefinition(seed=seed, geography="world", hydrology=SETTINGS, **values)


def moved(world):
    return Displacement(water_model(world)[0])


def samples(world, count=4000):
    """Random real positions: metres, or longitude and latitude."""
    rng = np.random.default_rng(1)
    if world.geometry == "sphere":
        return rng.uniform(-180, 180, count), np.rad2deg(np.arcsin(rng.uniform(-1, 1, count)))
    return rng.uniform(1, world.width_m - 1, count), rng.uniform(1, world.height_m - 1, count)


def gap_m(world, a, b):
    """Metres between points of the carrier, the short way round a wrapped world."""
    delta = a - b
    if world.geometry == "sphere":
        return np.linalg.norm(delta, axis=1) * world.radius_m
    if world.boundary == "wrap_x":
        delta[:, 0] -= np.rint(delta[:, 0] / world.width_m) * world.width_m
    return np.linalg.norm(delta, axis=1)


@pytest.mark.parametrize(
    "kind,changes,resolution",
    [(kind, {}, 64) for kind in WORLDS]
    # So narrow that the lattice around it is far finer than the backbone cells.
    + [("wrap_x", {"width_m": 4000.0, "height_m": 64_000.0}, n) for n in (64, 2)],
)
def test_displacement_keeps_orientation_and_has_an_inverse(kind, changes, resolution):
    settings = replace(SETTINGS, backbone_resolution=resolution)
    world = replace(make(kind, **changes), hydrology=settings)
    d = moved(world)
    first, second = samples(world)
    points = d.points(first, second)
    carrier = d.carrier(first, second)
    assert gap_m(world, carrier, points).mean() > 30  # it does displace
    # The Jacobian determinant in local tangent metres is positive everywhere: no folding.
    step = 0.01
    if world.geometry == "sphere":

        def tangents(of):
            east = np.cross((0.0, 0.0, 1.0), of)
            east /= np.linalg.norm(east, axis=1)[:, None]
            return east, np.cross(of, east)

        stepped = [
            d.carrier(*d.positions(d._step(points, step / world.radius_m * axis)))
            for axis in tangents(points)
        ]
        columns = [(other - carrier) * world.radius_m / step for other in stepped]
        jacobian = np.array(
            [[(c * axis).sum(axis=1) for c in columns] for axis in tangents(carrier)]
        )
    else:
        stepped = [d.carrier(first + step, second), d.carrier(first, second + step)]
        columns = [d._wrapped(other - carrier) / step for other in stepped]
        jacobian = np.array([[c[:, axis] for c in columns] for axis in (0, 1)])
    assert np.linalg.det(jacobian.transpose(2, 0, 1)).min() > 0.01
    assert gap_m(world, d.real(carrier[:500]), points[:500]).max() < 0.01


@pytest.mark.parametrize("kind", WORLDS)
def test_displacement_depends_on_the_position_only(kind):
    world = make(kind)
    d = moved(world)
    first, second = samples(world, 40_000)  # several internal batches
    whole = d.carrier(first, second)
    order = np.random.default_rng(2).permutation(first.size)
    parts = np.array_split(order, 7)
    again = np.empty_like(whole)
    for part in parts:
        again[part] = d.carrier(first[part], second[part])
    assert np.array_equal(again, whole)
    assert np.array_equal(moved(make(kind)).carrier(first, second), whole)
    assert not np.array_equal(moved(make(kind, seed=8)).carrier(first, second), whole)
    back = d.real(whole[:300])
    assert np.array_equal(np.vstack([d.real(whole[i : i + 100]) for i in (0, 100, 200)]), back)


@pytest.mark.parametrize("boundary", ["bounded", "wrap_x"])
def test_water_windows_hold_the_displaced_position_of_every_pixel(boundary):
    # Cells of 4 km, displaced by more than a kilometre: far beyond any query padding.
    world = make(boundary, width_m=256_000.0, height_m=256_000.0)
    base = water_model(world)[0]
    d = Displacement(base)
    x, y = -128 if boundary == "wrap_x" else 100_000, 60_000
    region = Region(x, y, 256, 256)
    (window,) = water_windows(world, base, region)
    axis = np.arange(256) + 0.5
    carrier = d.carrier(*np.broadcast_arrays(x + axis[None, :], y + axis[:, None]))
    u, v = (carrier / 4000).T
    assert np.abs(carrier - d.points(x + axis[None, :], y + axis[:, None])).max() > 500
    assert ((u - window.x_min) % 64 <= window.x_max - window.x_min).all()
    assert ((v >= window.y_min) & (v <= window.y_max)).all()


def test_displacement_is_continuous_across_the_wrap_join():
    world = make("wrap_x")
    d = moved(world)
    y = np.linspace(0, world.height_m, 2001)
    west = d.carrier(np.full(y.size, 0.001), y)
    east = d.carrier(np.full(y.size, world.width_m - 0.001), y)
    assert gap_m(world, west, east).max() < 0.05


def test_displacement_is_continuous_across_cube_seams_and_poles():
    world = make("sphere")
    d = moved(world)
    rng = np.random.default_rng(3)
    # Points on the twelve cube edges, and around both poles and the antimeridian.
    points = rng.uniform(-1, 1, (3000, 3))
    for row, point in enumerate(points):
        a, b = (row % 3, (row + 1) % 3)
        point[a], point[b] = np.sign(point[a]), np.sign(point[b])
    points = np.vstack((points, ((0, 0, 1), (0, 0, -1), (-1, 0, 0))))
    points /= np.linalg.norm(points, axis=1)[:, None]
    for axis in np.eye(3):
        near = d._step(points, 1e-7 * axis)  # 2 mm
        gap = gap_m(world, d.carrier(*d.positions(near)), d.carrier(*d.positions(points)))
        assert gap.max() < 0.05


def test_bounded_world_edges_map_onto_themselves():
    world = make("bounded")
    d = moved(world)
    along = np.linspace(0, world.width_m, 999)
    for edge in (0.0, world.width_m):
        fixed = np.full(along.size, edge)
        assert np.abs(d.carrier(fixed, along)[:, 0] - edge).max() < 1e-9
        assert np.abs(d.carrier(along, fixed)[:, 1] - edge).max() < 1e-9


@pytest.mark.parametrize("kind", WORLDS)
def test_tiles_of_a_region_are_bit_identical_to_the_whole(kind):
    world = make(kind)
    anchor = (44.0, 36.0) if kind == "sphere" else ()
    x = -128 if kind == "sphere" else 4000
    whole = generate_region(world, Region(x, x, 256, 256, *anchor))
    tiles = [
        [
            generate_region(world, Region(x + column, x + row, 128, 128, *anchor))
            for column in (0, 128)
        ]
        for row in (0, 128)
    ]
    assert np.array_equal(np.block(tiles), whole)


@cache
def confluence():
    """Saved-scale water and 1 m pixel centres around thin rivers that meet, displaced."""
    world = make("bounded")
    base, cells = water_model(world)
    d = Displacement(base)
    x, y = d.positions(d.real(np.array(((11875.0, 12625.0),))))  # a backbone cell with two inflows
    region = Region(int(x[0]) - 480, int(y[0]) - 480, 960, 960)  # no other river in view
    water = query_water(base, water_windows(world, base, region), cells)
    axis = np.arange(960) + 0.5
    return (
        WaterConditioner(base, water, cells),
        region.x_m + axis[None, :],
        region.y_m + axis[:, None],
    )


def components(mask):
    wet = set(map(tuple, np.argwhere(mask)))
    count = 0
    while wet:
        stack, count = [wet.pop()], count + 1
        while stack:
            row, column = stack.pop()
            for near in [(row + i, column + j) for i in (-1, 0, 1) for j in (-1, 0, 1)]:
                if near in wet:
                    wet.remove(near)
                    stack.append(near)
    return count


def test_thin_rivers_stay_unbroken_and_submerged_where_displaced():
    conditioner, x, y = confluence()
    category, surface = conditioner.sample(x, y)
    assert components(category == 3) == 1
    height = conditioner.apply(x, y, np.ones(category.shape))
    level = height * make("bounded").height_range_m
    assert (level[category > 0] < surface[category > 0]).all()


def test_without_the_width_floor_thin_rivers_break_up(monkeypatch):
    conditioner, x, y = confluence()
    monkeypatch.setattr(conditioning, "_MIN_HALF_M", 0.0)
    assert components(conditioner.sample(x, y)[0] == 3) > 1


def test_thin_rivers_on_a_sphere_are_wet_within_the_floor_of_their_course():
    world = make("sphere", seed=3, radius_m=50_000.0)
    base, cells = water_model(world)
    d = Displacement(base)
    region = Region(-96, -96, 192, 192, -135.59812311368898, -20.550375465956833)
    water = query_water(base, water_windows(world, base, region), cells)
    thin = [f for f in water.features if f.kind == "river" and 0 < f.width_m < 1.5]
    assert thin
    beside = []
    for river in thin:
        ends = conditioning._directions(*np.array(river.geometry).T)
        t = np.linspace(0.05, 0.95, 200)[:, None]
        for a, b in zip(ends[:-1], ends[1:], strict=True):
            course = a + t * (b - a)
            course = d.real(course / np.linalg.norm(course, axis=1)[:, None])
            ahead = np.gradient(course, axis=0)
            side = np.cross(course, ahead)
            side /= np.linalg.norm(side, axis=1)[:, None]
            step = 0.6 / world.radius_m * side
            beside += [course + step, course - step]
    lon, lat = d.positions(np.concatenate(beside))
    conditioner = WaterConditioner(base, water, cells)
    category, surface = conditioner.sample(lon, lat)
    assert (category > 0).all()
    # The terrain pass measures to the same nearest point: the bed there is under water.
    bed = conditioner.apply(lon, lat, np.ones(category.shape)) * world.height_range_m
    assert (world.height_min_m + bed < surface).all()


def test_a_turning_river_is_bent_towards_its_chord(monkeypatch):
    monkeypatch.setattr(Displacement, "_octave", lambda self, points, length, salt: points)
    monkeypatch.setattr(Displacement, "_smooth_courses", lambda self, points: points)
    base = water_model(make("bounded"))[0]
    d = Displacement(base)
    rivers = [f for f in base.features if f.kind == "river" and f.width_m > 0]
    turned = 0
    for out in rivers:
        centre, after = np.array(out.geometry)[:2, :2]
        inflows = [f for f in rivers if np.allclose(f.geometry[-1][:2], centre)]
        if not inflows:
            continue
        before = np.array(max(inflows, key=lambda f: f.area_m2).geometry[-2][:2])
        if (before - centre) @ (after - centre) != 0:
            continue  # straight
        chord = (before + after) / 2
        gap = np.linalg.norm(d.real(centre[None])[0] - chord)
        assert gap < 0.7 * np.linalg.norm(centre - chord)
        turned += 1
    assert turned


def _join_angles(world):
    """Degrees between the largest inflow and each side river, port to join, where rivers meet."""
    base = water_model(world)[0]
    d, mesh, drainage = base.displacement, base.mesh, base.drainage
    large = drainage.accumulation_m2 >= 8 * mesh.areas_m2.mean()
    dry = ~drainage.sea & ~drainage.lake
    inflows = {}
    for i in np.flatnonzero(large & dry & (drainage.targets >= 0)):
        if dry[drainage.targets[i]]:
            inflows.setdefault(int(drainage.targets[i]), []).append(i)
    axes = 3 if world.geometry == "sphere" else 2
    ports = d.real(mesh.vertex_positions[drainage.outlet_ports][:, :axes])
    centres = d.real(mesh.positions[:, :axes])
    angles = []
    for join, cells in inflows.items():
        cells.sort(key=lambda i: -drainage.accumulation_m2[i])
        arms = d._wrapped(ports[cells] - centres[join])
        arms /= np.linalg.norm(arms, axis=1)[:, None]
        angles += np.degrees(np.arccos(np.clip(arms[1:] @ arms[0], -1, 1))).tolist()
    return angles


def test_side_rivers_join_at_an_acute_angle():
    angles = _join_angles(make("sphere", seed=8))
    assert len(angles) > 300
    # On the grid every join is 90 or 180 degrees; bend cuts of the stem alone leave about 82.
    assert np.median(angles) < 72


def test_smoothing_alone_turns_side_rivers_downstream(monkeypatch):
    for warp in ("_bend", "_unbend"):
        monkeypatch.setattr(Displacement, warp, lambda self, points: points)
    monkeypatch.setattr(Displacement, "_octave", lambda self, points, length, salt: points)
    # Smoothed towards the join itself instead of the stem above it: about 88.
    assert np.median(_join_angles(make("sphere", seed=8))) < 86


def test_a_bend_cut_is_inverted_to_the_millimetre_on_a_huge_world():
    world = make("wrap_x", seed=3, width_m=4_000_000.0, height_m=4_000_000.0)
    d = moved(world)
    base = water_model(world)[0]
    cells = np.repeat(np.flatnonzero(d._shifts.any(axis=1)), 40)
    span = world.width_m / base.mesh.layout.columns
    points = base.mesh.positions[cells, :2]
    points = points + np.random.default_rng(1).uniform(-0.5, 0.5, points.shape) * span
    points = points.clip(1, world.width_m - 1)
    assert gap_m(world, d._bend(d._unbend(points)), points).max() < 0.001


def test_a_side_river_meets_a_straight_reach_at_a_slant(monkeypatch):
    monkeypatch.setattr(Displacement, "_octave", lambda self, points, length, salt: points)
    monkeypatch.setattr(Displacement, "_smooth_courses", lambda self, points: points)
    world = make("bounded")
    base = water_model(world)[0]
    mesh, drainage = base.mesh, base.drainage
    d = Displacement(base)
    cell = world.width_m / mesh.layout.columns
    large = drainage.accumulation_m2 >= 4 * mesh.areas_m2.mean()
    joined = 0
    for join in np.flatnonzero(d._shifts.any(axis=1)):
        centre = mesh.positions[join, :2]
        out = mesh.vertex_positions[drainage.outlet_ports[join], :2] - centre
        inflows = [i for i in np.flatnonzero(drainage.targets == join) if large[i]]
        if len(inflows) < 2:
            continue
        main = max(inflows, key=lambda i: drainage.accumulation_m2[i])
        if (mesh.vertex_positions[drainage.outlet_ports[main], :2] - centre) @ out >= 0:
            continue  # the stem turns here: a bend cut
        moved_m = d.real(centre[None])[0] - centre
        # Straight downstream, so the stem stays straight and a square side river slants.
        assert moved_m @ out / np.linalg.norm(out) > 0.15 * cell
        assert np.linalg.norm(moved_m) == pytest.approx(moved_m @ out / np.linalg.norm(out))
        joined += 1
    assert joined


def test_region_and_overview_agree_at_anchors():
    world = make("bounded", width_m=15872.0, height_m=15872.0)  # anchors on 1 m pixel centres
    overview = generate_overview(world)
    pixel = world.width_m / overview.shape[1]
    wet = np.argwhere(overview < world.sea_level_m / world.height_range_m * 65535)
    for row, column in wet[:: max(1, len(wet) // 5)]:
        x, y = (column + 0.5) * pixel, (row + 0.5) * pixel
        region = Region(int(x), int(y), 1, 1)
        assert x % 1 == 0.5 and generate_region(world, region)[0, 0] == overview[row, column]


def edge_distance(points, start, end):
    """Metres from each flat point to the nearest of the segments."""
    best = np.full(len(points), np.inf)
    for a, b in zip(start, end, strict=True):
        along = b - a
        t = np.clip((points - a) @ along / max(along @ along, 1e-30), 0, 1)
        best = np.minimum(best, np.linalg.norm(points - a - t[:, None] * along, axis=1))
    return best


def inside(points, start, end):
    """Even-odd rule over all ring edges."""
    result = np.zeros(len(points), dtype=bool)
    x, y = points.T
    for (ax, ay), (bx, by) in zip(start, end, strict=True):
        crosses = (ay > y) != (by > y)
        result[crosses] ^= x[crosses] < ax + (bx - ax) * (y[crosses] - ay) / (by - ay)
    return result


@cache
def exported():
    world = make("bounded")
    major = major_water(world)
    return world, major, overview_water_document(world, major)


def test_exported_outlines_follow_the_raster_footprint_within_the_stated_tolerance():
    world, _, document = exported()
    tolerance = document["geometry_tolerance_m"]
    assert tolerance == world.height_m / 512 / 4
    base, cells = water_model(world)
    for kind, code in (("sea", 1), ("lake", 2)):
        rings = [
            np.array(r) for f in document["features"] if f["kind"] == kind for r in f["polygons"]
        ]
        assert rings
        start = np.concatenate(rings)
        end = np.concatenate([np.roll(ring, -1, axis=0) for ring in rings])
        # Both sides of every edge just beyond the tolerance, and points anywhere.
        middle, along = (start + end) / 2, end - start
        normal = along[:, ::-1] * (1, -1) / np.maximum(np.linalg.norm(along, axis=1), 1e-9)[:, None]
        anywhere = np.random.default_rng(4).uniform(0, world.width_m, (20_000, 2))
        points = np.vstack((middle + 1.2 * tolerance * normal, middle - 1.2 * tolerance * normal))
        points = np.clip(np.vstack((points, anywhere)), 0, world.width_m)
        points = points[edge_distance(points, start, end) > tolerance]
        raster = WaterConditioner(base, cells=cells).sample(*points.T)[0]
        outlined = inside(points, start, end)
        assert outlined.any() and not outlined.all()
        if kind == "sea":
            assert np.array_equal(raster == code, outlined)
        else:  # smaller lakes are left out of the export
            assert np.isin(raster[outlined], (1, code)).all()


def test_exported_river_lines_follow_their_courses_within_the_stated_tolerance():
    world, major, document = exported()
    d = moved(world)
    records = {f["id"]: f for f in document["features"]}
    rivers = [f for f in major.features if f.kind == "river"]
    assert rivers
    for river in rivers:
        line = np.array(records[river.feature_id]["line"])
        carried = d.points(*np.array(river.geometry).T)
        t = np.linspace(0, len(carried) - 1, 64 * len(carried))
        course = np.stack(
            [np.interp(t, np.arange(len(carried)), carried[:, i]) for i in (0, 1)], axis=1
        )
        gap = edge_distance(d.real(course), line[:-1], line[1:])
        assert gap.max() <= document["geometry_tolerance_m"], river.feature_id
        surface = records[river.feature_id]["node_surface_m"]
        assert len(surface) == len(line) and (np.diff(surface) <= 1e-9).all()


def test_an_overview_denser_than_the_anchor_clearance_leaves_no_finer_water():
    settings = HydrologyDefinition(
        model="hierarchical-v1", backbone_resolution=4, min_river_area_m2=1.0
    )
    size = {"width_m": 1024.0, "height_m": 1024.0}  # 2 m between overview samples
    world = replace(make("bounded", **size), hydrology=settings)
    base, cells = water_model(world)
    water = query_water(base, (WaterWindow("flat", 0.0, 0.0, 4.0, 4.0),), cells)
    coarse = {f.feature_id for cell in cells for f in cell.inherited}
    coarse |= {f.feature_id for f in base.features}
    assert {f.feature_id for f in water.features} <= coarse


def test_saved_definition_records_the_displacement_and_rejects_other_constants():
    data = SETTINGS.to_dict()
    assert data["displacement"]["flat_amplitude_fraction"] == 0.1
    changed = data | {"displacement": data["displacement"] | {"bend_cut": 0.0}}
    with pytest.raises(ValueError, match="unsupported hydrology constants"):
        HydrologyDefinition.from_dict(changed)


@cache
def packed_lakes():
    """A backbone and thresholds that pack lakes; seed 8 has several levels side by side."""
    settings = HydrologyDefinition(
        model="hierarchical-v1",
        backbone_resolution=16,
        min_river_area_m2=1.0,
        min_backbone_lake_depth_m=0.5,
    )
    world = replace(make("bounded", seed=8, overview_resolution=8), hydrology=settings)
    base, cells = water_model(world)
    return cells, query_water(base, (WaterWindow("flat", 0.0, 0.0, 4.0, 4.0),), cells)


def test_fine_lakes_have_convex_parts_and_meet_the_threshold_with_their_final_area():
    cells, water = packed_lakes()
    coarse = {f.feature_id for cell in cells for f in cell.inherited}
    lakes = [f for f in water.features if f.kind == "lake" and f.feature_id not in coarse]
    assert lakes
    for lake in lakes:
        area, corners = 0.0, []  # distinct corners of each outline
        for shape in water.footprints:
            if shape.feature_id != lake.feature_id:
                continue
            for part in shape.convex:
                x, y = np.asarray(part)[:, :2].T
                edges = np.stack((np.roll(x, -1) - x, np.roll(y, -1) - y))
                turns = edges[0] * np.roll(edges[1], -1) - edges[1] * np.roll(edges[0], -1)
                assert (turns >= -1e-6).all() or (turns <= 1e-6).all()
            x, y = np.asarray(shape.vertices)[:, :2].T
            corners.append(len(np.unique(np.round(np.stack((x, y), axis=1), 6), axis=0)))
            area += abs(x @ np.roll(y, -1) - y @ np.roll(x, -1)) / 2
        assert area == pytest.approx(lake.area_m2) and area >= SETTINGS.min_lake_area_m2
        assert max(corners) > 4  # rounded, not the child rectangles


def test_lakes_with_different_surfaces_never_touch():
    cells, water = packed_lakes()
    shapes = [s for cell in cells for s in cell.footprints] + list(water.footprints)
    lakes = list({(s.parent_id, s.vertices): s for s in shapes if s.kind == "lake"}.values())
    parts = [[np.asarray(p)[:, :2] for p in s.convex] for s in lakes]
    low = np.array([np.concatenate(rings).min(axis=0) for rings in parts])
    high = np.array([np.concatenate(rings).max(axis=0) for rings in parts])
    close = 0
    for i, lake in enumerate(lakes):
        for j in np.flatnonzero(np.all((low <= high[i] + 1) & (high >= low[i] - 1), axis=1)):
            if j > i and lakes[j].surface_m != lake.surface_m:
                close += 1
                apart = all(separated(a, b) for a in parts[i] for b in parts[j])
                assert apart, (lake.feature_id, lakes[j].feature_id)
    assert close


def separated(a, b):
    """Whether two convex polygons have a gap between them (separating axis)."""
    for ring in (a, b):
        for x, y in np.roll(ring, -1, axis=0) - ring:
            u, v = a @ (-y, x), b @ (-y, x)
            if max(v.min() - u.max(), u.min() - v.max()) > 1e-6 * np.hypot(x, y):
                return True
    return False


def test_shore_corners_average_the_cells_unless_they_meet_only_diagonally():
    mesh = water_model(make("bounded"))[0].mesh
    corner = next(
        v
        for v, cells in enumerate(mesh.vertex_sources)
        if mesh.vertex_is_corner[v] and len(cells) == 4
    )
    a, b, c, e = mesh.vertex_sources[corner]
    diagonal = next(j for j in (b, c, e) if j not in mesh.neighbours[a])
    beside = next(j for j in (b, c, e) if j in mesh.neighbours[a])
    ground = np.full(len(mesh.cell_ids), 10.0)
    ground[[a, beside]] = 0.0
    assert shore_height(mesh, ground, 8.0, corner) == 5.0
    ground[beside] = 10.0
    ground[diagonal] = 0.0
    assert shore_height(mesh, ground, 8.0, corner) == 10.0


@pytest.mark.parametrize(
    "kind,windows",
    [
        ("bounded", [("flat", 1.0, 1.0, 2.0, 2.0)]),
        ("wrap_x", [("flat", 3.7, 1.0, 4.0, 1.5), ("flat", 0.0, 1.0, 0.3, 1.5)]),
        ("sphere", [(face, 0.0, 0.0, 4.0, 4.0) for face in ("+x", "-x", "+y", "-y", "+z", "-z")]),
    ],
)
def test_finer_water_is_dry_within_a_metre_of_every_anchor(kind, windows):
    # Anchors are fixed in the world, finer water is routed on the displaced carrier.
    size = {"radius_m": 2000.0} if kind == "sphere" else {}
    resolution = 64 if kind == "sphere" else 256  # sparse enough to leave finer water
    # A coarse backbone and a low river threshold give finer rivers and lakes near many anchors.
    settings = HydrologyDefinition(
        model="hierarchical-v1", backbone_resolution=4, min_river_area_m2=1.0
    )
    world = make(kind, seed=42, overview_resolution=resolution, **size)
    world = replace(world, hydrology=settings)
    base, cells = water_model(world)
    water = query_water(base, tuple(WaterWindow(*w) for w in windows), cells)
    rows, columns = overview_shape(world)
    if world.geometry == "sphere":
        x = -180 + (np.arange(columns) + 0.5) * 360 / columns
        y = 90 - (np.arange(rows) + 0.5) * 180 / rows
        step_y = np.degrees(0.99 / world.radius_m)
    else:
        x = (np.arange(columns) + 0.5) * world.width_m / columns
        y = (np.arange(rows) + 0.5) * world.height_m / rows
        step_y = 0.99
    x, y = (v.ravel() for v in np.meshgrid(x, y))
    step_x = step_y / np.cos(np.radians(y)) if world.geometry == "sphere" else step_y
    angles = np.arange(8) * np.pi / 4
    at_x = np.concatenate([x, *(x + step_x * np.cos(a) for a in angles)])
    at_y = np.concatenate([y, *(y + step_y * np.sin(a) for a in angles)])
    coarse = WaterConditioner(base, cells=cells).sample(at_x, at_y)[0]
    finer = WaterConditioner(base, water, cells).sample(at_x, at_y)[0]
    assert not np.any((coarse == 0) & (finer != 0))
    inherited = {f.feature_id for cell in cells for f in cell.inherited}
    assert any(f.feature_id not in inherited for f in water.features)


def _tangents(of):
    """Two unit vectors at right angles on the sphere at each of `of`."""
    helper = np.where(np.abs(of[:, 2:]) < 0.9, (0.0, 0.0, 1.0), (1.0, 0.0, 0.0))
    east = np.cross(helper, of)
    east /= np.linalg.norm(east, axis=1)[:, None]
    return east, np.cross(of, east)


def _smoothed_world(kind, resolution=64):
    world = make(kind)
    return replace(world, hydrology=replace(SETTINGS, backbone_resolution=resolution))


@pytest.mark.parametrize(
    "kind,resolution", [(kind, 64) for kind in WORLDS] + [("sphere", 4), ("sphere", 7)]
)
def test_smoothing_never_folds(kind, resolution):
    world = _smoothed_world(kind, resolution)
    d = moved(world)
    points = d.points(*samples(world, 40_000))
    if kind == "sphere":  # and close to the cube corners, where the grid is most skewed
        rng = np.random.default_rng(2)
        corners = np.array(list(itertools.product((-1.0, 1.0), repeat=3))) / 3**0.5
        near = corners[rng.integers(8, size=40_000)]
        near = near + rng.normal(size=near.shape) * (np.pi / 2 / resolution)
        points = np.concatenate([points, near / np.linalg.norm(near, axis=1)[:, None]])
    image = d._smooth_courses(points)
    assert gap_m(world, image, points).max() > 30  # it does smooth
    columns = []
    step = 0.01
    if world.geometry == "sphere":
        east, north = _tangents(points)
        # The frame of the source point, carried to the tangent plane of its image.
        across = east - (east * image).sum(axis=1)[:, None] * image
        across /= np.linalg.norm(across, axis=1)[:, None]
        up = np.cross(image, across)
        for axis in (east, north):
            ahead, behind = (
                d._smooth_courses(d._step(points, sign * step / world.radius_m * axis))
                for sign in (1, -1)
            )
            delta = (ahead - behind) * world.radius_m / (2 * step)
            columns.append(np.stack(((delta * across).sum(axis=1), (delta * up).sum(axis=1)), 1))
    else:
        inner = np.clip(points, 1, (world.width_m - 1, world.height_m - 1))
        for axis in ((step, 0.0), (0.0, step)):
            delta = d._smooth_courses(inner + axis) - d._smooth_courses(inner - axis)
            columns.append(d._wrapped(delta) / (2 * step))
    jacobian = np.stack(columns, axis=2)
    assert np.linalg.det(jacobian).min() > 0
    # The offset alone has a Lipschitz constant below 1, so no two points can ever meet.
    bound = 0.90 if kind == "sphere" else 0.88
    assert np.linalg.svd(np.eye(2) - jacobian, compute_uv=False)[:, 0].max() < bound


def test_smoothing_offsets_never_differ_by_more_than_their_cap():
    rng = np.random.default_rng(6)
    pairs = np.array([(i, j) for i in range(60) for j in (i + 1, i + 7) if j < 60])
    cap = rng.uniform(0.5, 1.5, len(pairs))
    room = rng.uniform(0, 20, 60)
    offset = _limited(rng.normal(scale=10, size=(60, 2)), room, pairs, cap)
    difference = np.linalg.norm(offset[pairs[:, 0]] - offset[pairs[:, 1]], axis=1)
    assert (difference <= cap * (1 + 1e-12)).all()
    assert (np.linalg.norm(offset, axis=1) <= room * (1 + 1e-12)).all()
    assert difference.max() > 0.5


def test_detail_is_read_before_smoothing_and_bend_cuts(monkeypatch):
    world = make("bounded")
    first, second = samples(world)
    carrier, detail = moved(world).carrier_and_detail(first, second)
    assert gap_m(world, carrier, detail).max() > 30
    monkeypatch.setattr(Displacement, "_smooth_courses", lambda self, points: points)
    monkeypatch.setattr(Displacement, "_bend", lambda self, points: points)
    np.testing.assert_array_equal(moved(world).carrier(first, second), detail)


def test_routing_and_smoothing_draw_from_their_own_streams(monkeypatch):
    routing, smoothed = [], []

    def recorder(names):
        return lambda seed, name: names.append(name) or step_rng(seed, name)

    monkeypatch.setattr(seeds, "step_rng", recorder(routing))
    monkeypatch.setattr(smoothing, "step_rng", recorder(smoothed))
    world = make("bounded")
    Displacement(generate_backbone(world, world.hydrology))
    assert routing.count("world.water.routing") == 1
    assert "world.water.smoothing" not in routing
    assert smoothed == ["world.water.smoothing"]


@pytest.mark.parametrize("kind", ["wrap_x", "sphere"])
def test_smoothing_is_continuous_across_the_wrap_join_and_cube_edges(kind):
    world = make(kind)
    d = moved(world)
    rng = np.random.default_rng(4)
    if kind == "wrap_x":
        y = rng.uniform(0, world.height_m, 20_000)
        near = np.stack((np.full_like(y, 1e-6), y), axis=1)
        far = np.stack((np.full_like(y, world.width_m - 1e-6), y), axis=1)
    else:  # points on a cube edge, moved a hair to either side
        points = rng.uniform(-1, 1, (20_000, 3))
        axis = rng.integers(3, size=len(points))
        rows = np.arange(len(points))
        for other in (axis, (axis + 1) % 3):
            points[rows, other] = np.where(points[rows, other] < 0, -1.0, 1.0)
        nudge = rng.normal(size=points.shape) * 1e-9
        near, far = (
            (p / np.linalg.norm(p, axis=1)[:, None]) for p in (points + nudge, points - nudge)
        )
    assert gap_m(world, d._smooth_courses(near), d._smooth_courses(far)).max() < 0.01


@pytest.mark.parametrize("kind", list(WORLDS))
def test_carrier_real_and_detail_points_round_trip(kind):
    world = make(kind)
    d = moved(world)
    first, second = samples(world)
    carrier, detail = d.carrier_and_detail(first, second)
    np.testing.assert_array_equal(carrier, d.carrier(first, second))
    assert gap_m(world, d.detail(carrier), detail).max() < 0.01
    assert gap_m(world, d.carrier(*d.positions(d.real(carrier))), carrier).max() < 0.01


def test_inverses_converge_where_a_huge_world_is_squeezed_most():
    world = make("wrap_x", seed=3, width_m=4_000_000.0, height_m=4_000_000.0)
    d = moved(world)
    carrier, detail = d.carrier_and_detail(*samples(world, 200_000))
    assert gap_m(world, d.detail(carrier), detail).max() < 0.02


def test_the_carrier_stretches_less_than_the_reach_rules_assume():
    # Large cells and a seed that once went past the bound.
    world = make("wrap_x", seed=3, width_m=4_000_000.0, height_m=4_000_000.0)
    d = moved(world)
    first, second = samples(world, 200_000)
    columns = d.columns(first, second, d.carrier(first, second))
    largest = np.linalg.svd(columns, compute_uv=False)[:, 0].max()
    assert largest < conditioning._MAX_STRETCH <= water_refinement._REACH_STRETCH
