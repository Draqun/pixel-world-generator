import math
from dataclasses import replace

import numpy as np
import pytest

from pixel_world import conditioning
from pixel_world import water_refinement as fine
from pixel_world import world_water as water
from pixel_world.conditioning import WaterConditioner
from pixel_world.displacement import Displacement
from pixel_world.overview import anchor_distance_m
from pixel_world.world import WorldDefinition

SEA, LAKE, RIVER = 1, 2, 3


def world(geometry="flat", **kwargs):
    dimensions = (
        {"radius_m": 2000} if geometry == "sphere" else {"width_m": 16000, "height_m": 16000}
    )
    return WorldDefinition(seed=42, geometry=geometry, geography="world", **(dimensions | kwargs))


def backbone(definition=None, **kwargs):
    settings = water.HydrologyDefinition(model="hierarchical-v1", backbone_resolution=4, **kwargs)
    return water.generate_backbone(definition or world(), settings)


def routed(base, ground):
    """The same mesh with hand-picked coarse ground: real routing, lakes and oceans."""
    drainage = water.solve_backbone(base.mesh, ground, base.world.sea_level_m, base.settings)
    return replace(
        base,
        drainage=drainage,
        features=water.backbone_features(base.mesh, drainage, base.settings),
        oceans=water.ocean_polygons(base.mesh, drainage, base.world.sea_level_m),
    )


def dry(definition=None):
    """A backbone without any wet geometry, so tests own every constraint."""
    base = backbone(definition, min_river_area_m2=1e15)
    return routed(base, np.full(len(base.mesh.cell_ids), 200.0))


def river(identity, points, surfaces, width=20.0, nodes=None):
    return water.WaterFeature(
        identity,
        "river",
        nodes or (identity,) * len(points),
        tuple(points),
        (),
        tuple(surfaces),
        1e6,
        width,
    )


def refined(base, features=(), footprints=()):
    return fine.RefinedWater(
        base.world,
        base.settings,
        base.model_id,
        base.settings.finest_cell_span_m,
        (),
        tuple(features),
        tuple(footprints),
        0,
        0,
    )


def square(identity, kind, x0, y0, size, surface):
    corners = ((x0, y0), (x0 + size, y0), (x0 + size, y0 + size), (x0, y0 + size))
    vertices = tuple((float(x), float(y), 0.0) for x, y in corners)
    return fine.WaterFootprint(identity, kind, vertices, surface, "flat:0:0:0")


def assert_submerged(base, conditioner, x, y, height):
    """Every wet sample stays one whole height step under its surface after quantization."""
    definition = base.world
    step = definition.height_range_m / 65535
    encoded = np.rint(conditioner.apply(x, y, height) * 65535)
    category, surface = conditioner.sample(x, y)
    wet = category > 0
    bed = definition.height_min_m + encoded[wet] * step
    assert np.all(bed <= surface[wet] - step + 1e-9)
    assert np.all(np.isnan(surface[~wet]))
    return category, surface


def grid(size=16000, count=321):
    axis = np.linspace(0, size - 1, count)
    return np.meshgrid(axis, axis)


@pytest.mark.usefixtures("undisplaced")
def test_inherited_river_cuts_an_obstructing_hill():
    base = backbone()
    feature = next(f for f in base.features if f.kind == "river")
    points = np.asarray(feature.geometry)
    middle = (points[:-1] + points[1:]) / 2
    conditioner = WaterConditioner(base)
    result = conditioner.apply(middle[:, 0], middle[:, 1], np.ones(len(middle)))
    assert np.all(result < 1)
    category, _ = assert_submerged(
        base, conditioner, middle[:, 0], middle[:, 1], np.ones(len(middle))
    )
    assert np.all(category > 0)


@pytest.mark.parametrize("sea_level", [80.0, 80.001])
def test_sea_river_and_lake_beds_keep_positive_depth_and_lakes_are_flat(sea_level):
    base = backbone(world(sea_level_m=sea_level))
    x, y = grid()
    height = np.ones_like(x)
    category, _ = assert_submerged(base, WaterConditioner(base), x, y, height)
    assert {SEA, RIVER} <= set(category.ravel())

    mesh = base.mesh
    basin = routed(base, np.where(mesh.boundary, 100.003, 10.0))
    category, surface = assert_submerged(basin, WaterConditioner(basin), x, y, height)
    assert np.any(category == LAKE)
    assert set(surface[category == LAKE]) == {100.003}


def test_sea_takes_precedence_over_lake_and_lake_over_river():
    base = dry()
    features = refined(
        base,
        [river("river:a", [(100, 150), (900, 150)], [100.0, 90.0])],
        [
            square("lake:a", "lake", 200, 100, 200, 110.0),
            square("sea:a", "sea", 300, 100, 200, 80.0),
        ],
    )
    conditioner = WaterConditioner(base, features)
    x = np.array([150.0, 250.0, 350.0, 450.0, 700.0])
    category, surface = assert_submerged(base, conditioner, x, np.full(5, 150.0), np.ones(5))
    assert category.tolist() == [RIVER, LAKE, SEA, SEA, RIVER]
    assert surface[[1, 2, 3]].tolist() == [110.0, 80.0, 80.0]


@pytest.mark.usefixtures("undisplaced")
def test_terrain_outside_influence_is_bit_identical():
    base = dry()
    feature = river("river:a", [(5000, 5000), (6000, 5000)], [150.0, 140.0])
    lake = square("lake:a", "lake", 9000, 9000, 500, 120.0)
    conditioner = WaterConditioner(base, refined(base, [feature], [lake]))
    x, y = grid(count=801)
    height = np.random.default_rng(3).random(x.shape)
    result = conditioner.apply(x, y, height)
    along = np.hypot(np.maximum(np.maximum(5000 - x, x - 6000), 0), y - 5000)
    shore = np.hypot(
        np.maximum(np.maximum(9000 - x, x - 9500), 0),
        np.maximum(np.maximum(9000 - y, y - 9500), 0),
    )
    outside = (along >= 40) & (shore >= 128)
    assert np.array_equal(result[outside], height[outside])
    assert np.any(result != height)
    # Ground rises only on the bank of a lake, and in it only near the shore.
    raised = result > height
    inside = np.minimum(np.minimum(x - 9000, 9500 - x), np.minimum(y - 9000, 9500 - y))
    assert (raised & (shore > 0)).any() and (raised & (inside > 0)).any()
    assert ((shore[raised] < 128) & (inside[raised] < 24)).all()
    assert (anchor_distance_m(base.world, x, y)[raised] > 0).all()


@pytest.mark.usefixtures("undisplaced")
@pytest.mark.parametrize("width,limit", [(20.0, 40.0), (64.0, 128.0)])
def test_river_bank_is_continuous_from_wet_edge_to_untouched_terrain(width, limit):
    base = dry()
    feature = river("river:a", [(5000, 5000), (6000, 5000)], [150.0, 150.0], width)
    conditioner = WaterConditioner(base, refined(base, [feature]))
    offset = np.arange(0, limit + 10, 0.01)
    result = conditioner.apply(np.full(offset.shape, 5500.5), 5000 + offset, np.ones_like(offset))
    assert np.all(np.diff(result) >= 0)
    assert np.max(np.diff(result)) < 1e-3
    assert np.all(result[offset >= limit] == 1)
    assert np.all(result[offset < limit - 1] < 1)
    wet = offset <= width / 2
    assert np.ptp(result[wet]) == 0
    assert conditioner.sample(np.full(2, 5500.5), 5000 + np.array([width / 2, width / 2 + 0.01]))[
        0
    ].tolist() == [RIVER, 0]


@pytest.mark.usefixtures("undisplaced")
def test_lake_bank_is_continuous_and_stops_128_metres_from_the_shore():
    base = dry()
    lake = square("lake:a", "lake", 9000, 9000, 500, 120.0)
    conditioner = WaterConditioner(base, refined(base, footprints=[lake]))
    offset = np.arange(-10, 140, 0.01)
    result = conditioner.apply(9500 + offset, np.full(offset.shape, 9250.5), np.ones_like(offset))
    assert np.all(np.diff(result) >= -1e-15)
    assert np.max(np.diff(result)) < 1e-3
    assert np.all(result[offset >= 128] == 1)
    assert np.all(result[offset < 127] < 1)


@pytest.mark.usefixtures("undisplaced")
def test_inherited_river_crossing_an_anchor_applies_at_full_strength():
    # Anchors of a 4 by 4 overview are the backbone cell centres that rivers start from.
    base = backbone(world(overview_resolution=4))
    feature = next(f for f in base.features if f.kind == "river")
    x, y = np.asarray(feature.geometry[0])[:, None]
    assert anchor_distance_m(base.world, x, y)[0] < 1e-9
    conditioner = WaterConditioner(base)
    category, _ = assert_submerged(base, conditioner, x, y, np.ones(1))
    assert category[0] > 0
    assert conditioner.apply(x, y, np.ones(1))[0] < 1


def test_finer_water_never_changes_anchor_values():
    base = dry(world(overview_resolution=16))
    # Deliberately violate the placement clearance: the taper alone must protect anchors.
    feature = river("river:fine", [(100, 1500), (4000, 1500)], [150.0, 140.0], 40.0)
    lake = square("lake:fine", "lake", 5200, 5200, 600, 120.0)
    features = refined(base, [feature], [lake])
    with_water, coarse = WaterConditioner(base, features), WaterConditioner(base)
    centre = (np.arange(16) + 0.5) * 1000
    x, y = np.meshgrid(centre, centre)
    height = np.random.default_rng(5).random(x.shape) / 2 + 0.5
    assert np.array_equal(with_water.apply(x, y, height), coarse.apply(x, y, height))
    for distance in (0.5, 1.0):
        moved = with_water.apply(x + distance, y, height)
        assert np.any(moved != coarse.apply(x + distance, y, height))
    half = with_water.apply(np.array([1500.5]), np.array([1500.0]), np.ones(1))[0]
    full = with_water.apply(np.array([1501.0]), np.array([1500.0]), np.ones(1))[0]
    assert full < half < 1

    # The same comparison over a backbone that already lowers anchors.
    real = backbone(world(overview_resolution=4))
    features = fine.query_water(real, (fine.WaterWindow("flat", 0.0, 0.0, 1.0, 1.0),))
    centre = (np.arange(4) + 0.5) * 4000
    x, y = np.meshgrid(centre, centre)
    extra = river("river:x", [(1000, 2000), (3000, 2000)], [90.0, 90.0])
    features = replace(features, features=(*features.features, extra))
    height = np.ones_like(x)
    a = WaterConditioner(real, features).apply(x, y, height)
    b = WaterConditioner(real).apply(x, y, height)
    assert np.array_equal(a, b)
    assert np.any(b < 1)


@pytest.mark.parametrize("geometry", ["flat", "sphere"])
def test_result_is_independent_of_batching_order_and_query_window(geometry, monkeypatch):
    base = backbone(world(geometry), min_river_area_m2=1000)
    windows = [
        fine.WaterWindow("flat" if geometry == "flat" else "+x", 0.0, 0.0, end, end)
        for end in (1.0, 1.5)
    ]
    near, wide = (fine.query_water(base, (w,)) for w in windows)
    rng = np.random.default_rng(7)
    if geometry == "flat":
        x, y = rng.uniform(0, 4000, (2, 4000))
    else:
        # The first quarter of face +x: every sample is covered by both query windows.
        x, y = rng.uniform(-42, -30, 4000), rng.uniform(22, 32, 4000)
    # Finer rivers are too thin to hit at random: put some samples on their courses.
    inherited = {f.feature_id for p in fine.root_cells(base) for f in p.inherited}
    courses = [p for f in near.features if f.feature_id not in inherited for p in f.geometry]
    on = np.asarray(courses, dtype=float)[:1000]
    moved = Displacement(base)
    x[: len(on)], y[: len(on)] = moved.positions(moved.real(moved.points(*on.T[:2])))
    height = rng.random(x.shape)
    conditioner = WaterConditioner(base, near)
    whole = conditioner.apply(x, y, height)
    assert np.any(whole != WaterConditioner(base).apply(x, y, height))
    assert np.array_equal(WaterConditioner(base, wide).apply(x, y, height), whole)
    shuffled = replace(near, features=near.features[::-1], footprints=near.footprints[::-1])
    order = rng.permutation(x.size)
    again = WaterConditioner(base, shuffled).apply(x[order], y[order], height[order])
    assert np.array_equal(again, whole[order])
    category, surface = conditioner.sample(x, y)
    monkeypatch.setattr(conditioning, "_BATCH", 97)
    assert np.array_equal(conditioner.apply(x, y, height), whole)
    parts = [conditioner.apply(x[i : i + 13], y[i : i + 13], height[i : i + 13]) for i in (0, 13)]
    assert np.array_equal(np.concatenate(parts), whole[:26])
    shaped = conditioner.apply(x.reshape(40, 100), y.reshape(40, 100), height.reshape(40, 100))
    assert np.array_equal(shaped, whole.reshape(40, 100))
    part = conditioner.sample(x, y)
    assert np.array_equal(part[0], category)
    assert np.array_equal(part[1], surface, equal_nan=True)


@pytest.mark.parametrize(
    "definition",
    [world(), world("sphere"), world("sphere", radius_m=200000), world(boundary="wrap_x")],
    ids=["flat", "small-sphere", "large-sphere", "wrap"],
)
def test_spatial_index_finds_the_same_constraints_as_testing_every_pair(definition, monkeypatch):
    base = backbone(definition, min_river_area_m2=1000)
    conditioner = WaterConditioner(base)
    # Samples scattered within reach of real geometry, where a missed candidate would show.
    rng = np.random.default_rng(11)
    anchors = np.concatenate(
        (
            conditioner._vertices.reshape(-1, conditioner._vertices.shape[-1]),
            conditioner._ends.mean(axis=1),
        )
    )
    near = anchors[rng.integers(0, len(anchors), 1500)] * conditioner._scale
    near = near + rng.uniform(-150, 150, near.shape)
    if definition.geometry == "sphere":
        x = np.degrees(np.arctan2(near[:, 1], near[:, 0]))
        y = np.degrees(np.arctan2(near[:, 2], np.hypot(near[:, 0], near[:, 1])))
    else:
        x, y = near[:, 0], np.clip(near[:, 1], 0, 15999)
    height = np.ones_like(x)
    indexed = conditioner.apply(x, y, height), *conditioner.sample(x, y)
    assert np.any(indexed[0] < 1)

    def every_pair(index, points):
        count = len(index.low)
        yield np.repeat(np.arange(len(points)), count), np.tile(np.arange(count), len(points))

    monkeypatch.setattr(conditioning._Index, "pairs", every_pair)
    monkeypatch.setattr(conditioning, "_BATCH", 100)
    brute = conditioner.apply(x, y, height), *conditioner.sample(x, y)
    for found, expected in zip(indexed, brute, strict=True):
        assert np.array_equal(found, expected, equal_nan=found.dtype.kind == "f")


def test_work_per_sample_stays_small_when_banks_cover_the_whole_world(monkeypatch):
    # At 500 m the shoreline triangles are 4 m wide and thousands lie within 128 m of a sample.
    settings = water.HydrologyDefinition(model="hierarchical-v1")
    base = water.generate_backbone(world(width_m=500, height_m=500), settings)
    conditioner = WaterConditioner(base)
    original, evaluated = conditioning._closest, [0]

    def counted(*args):
        result = original(*args)
        evaluated[0] += result[0].size
        return result

    monkeypatch.setattr(conditioning, "_closest", counted)
    # A one-metre window on dry land by the water, where every sample needs a bank distance.
    coarse = np.arange(40.0, 460.0, 10.0)
    cx, cy = np.meshgrid(coarse, coarse)
    category, _ = conditioner.sample(cx, cy)
    dry_wet = np.argwhere((category[:, :-4] == 0) & (category[:, 4:] > 0))
    row, column = dry_wet[len(dry_wet) // 2]
    evaluated[0] = 0
    x, y = np.meshgrid(coarse[column] + np.arange(-32, 32), coarse[row] + np.arange(-32, 32))
    result = conditioner.apply(x, y, np.ones_like(x))
    assert np.any(result < 1) and np.any(conditioner.sample(x, y)[0] == 0)
    assert 0 < evaluated[0] < 200 * x.size


def lake_patchwork(seed, size=17.0):
    """Lakes on a shared grid: common edges, T-junctions, duplicates, both windings, 3 levels."""
    rng = np.random.default_rng(seed)
    lakes = []
    for k in range(60):
        column, row = rng.integers(0, 8, 2)
        side = size * float(rng.choice([1, 1, 1, 2, 0.5]))
        level = float(rng.choice([100.0, 100.0, 100.0, 130.0, 90.0]))
        # The squares of one level are the parts of one lake.
        lake = square(f"lake:{level}", "lake", 3000 + column * size, 3000 + row * size, side, level)
        if k % 7 == 0:
            lake = replace(lake, vertices=lake.vertices[::-1])
        lakes.append(lake)
        if k % 13 == 0:
            lakes.append(replace(lake, parent_id="flat:0:0:1"))
    return lakes


@pytest.mark.parametrize("seed", [1, 2])
def test_shared_shores_and_culling_combine_the_single_lakes(seed, monkeypatch):
    base = dry()
    lakes = lake_patchwork(seed)
    together = WaterConditioner(base, refined(base, footprints=lakes))
    assert len(together._shore) < 4 * len(lakes)  # some shared edges cancelled
    axis = np.arange(2850.25, 3300, 2.5)
    x, y = np.meshgrid(axis, axis)
    height = np.random.default_rng(seed).random(x.shape) / 2 + 0.5
    levels = sorted({lake.surface_m for lake in lakes})
    alone = [
        WaterConditioner(base, refined(base, footprints=[s for s in lakes if s.surface_m == level]))
        for level in levels
    ]
    lowered = np.min([np.minimum(one.apply(x, y, height), height) for one in alone], axis=0)
    crests = together._crest(np.array(levels))[:, None, None] / 65535
    # On ground at zero a lake alone shows its share in its bank.
    share = np.array([one.apply(x, y, np.zeros_like(x)) for one in alone]) / crests
    wet = np.any([one.sample(x, y)[0] > 0 for one in alone], axis=0)
    result = together.apply(x, y, height)
    away = anchor_distance_m(base.world, x, y) > 1
    blended = ~wet & away & (share.max(axis=0) < 0.999)
    share = np.where(blended, share, 0)
    weight = share / (1 - share)
    expected = (height + (weight * crests).sum(axis=0)) / (1 + weight.sum(axis=0))
    assert ((share > 0).sum(axis=0) > 1).any()
    np.testing.assert_allclose(result[blended], expected[blended], rtol=0, atol=1e-9)
    # On the brink of several lakes the ground lies between their levels.
    brink = ~wet & away & ~blended
    assert (result[brink] >= crests.min() - 1e-3).all()
    assert (result[brink] <= crests.max() + 1e-3).all()
    # Beds depend on the shore of the union; see test_the_bed_of_a_lake_slopes_down_from_its_shore.
    assert (result[wet] >= lowered[wet] - 1e-12).all()
    bed = together._bed(together.sample(x, y)[1][wet & away]) / 65535
    assert (result[wet & away] <= np.maximum(lowered[wet & away], bed) + 1e-12).all()
    assert np.array_equal(together.sample(x, y)[0] > 0, wet)
    # Splitting the candidates into tiny chunks changes the cost only.
    monkeypatch.setattr(conditioning, "_PAIRS", 50)
    assert np.array_equal(together.apply(x, y, height), result)
    # Widely spaced samples take the direct lookup instead of the shared cull.
    sparse = together.apply(x[::16, ::16], y[::16, ::16], height[::16, ::16])
    assert np.array_equal(sparse, result[::16, ::16])


@pytest.mark.usefixtures("undisplaced")
def test_geometry_crossing_the_wrap_join_is_continuous():
    base = dry(world(boundary="wrap_x"))
    feature = river("river:a", [(15900, 3000), (100, 3000)], [150.0, 140.0])
    lake = square("lake:a", "lake", 15950, 6000, 100, 120.0)
    # A footprint reaching across the join is stored with its far vertices wrapped to zero.
    lake = replace(lake, vertices=tuple((x % 16000, y, z) for x, y, z in lake.vertices))
    conditioner = WaterConditioner(base, refined(base, [feature], [lake]))
    x = np.array([15950.0, 0.0, 50.0, 16000.0, -50.0, 8000.0])
    category, _ = conditioner.sample(x, np.full(6, 3000.0))
    assert category.tolist() == [RIVER, RIVER, RIVER, RIVER, RIVER, 0]
    category, _ = conditioner.sample(x, np.full(6, 6050.0))
    assert category.tolist() == [LAKE, LAKE, LAKE, LAKE, LAKE, 0]
    near = conditioner.apply(np.array([-1e-7, 1e-7]), np.full(2, 3030.0), np.ones(2))
    assert near[0] == pytest.approx(near[1], abs=1e-9)
    assert near[0] < 1


@pytest.mark.usefixtures("undisplaced")
@pytest.mark.parametrize(
    "ends",
    [((30.0, 10.0), (60.0, 10.0)), ((0.0, 80.0), (180.0, 80.0)), ((170.0, 0.0), (-170.0, 0.0))],
    ids=["cube-seam", "pole", "antimeridian"],
)
def test_spherical_arcs_are_measured_on_the_sphere(ends):
    radius = 20000.0
    base = dry(world("sphere", radius_m=radius))
    feature = river("river:a", ends, [150.0, 140.0], 20.0)
    conditioner = WaterConditioner(base, refined(base, [feature]))

    def unit(lon, lat):
        lon, lat = np.radians(lon), np.radians(lat)
        return np.array(
            [np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)], dtype=float
        )

    a, b = unit(*ends[0]), unit(*ends[1])
    normal = np.cross(a, b) / np.linalg.norm(np.cross(a, b))
    arc = math.acos(np.dot(a, b))
    for fraction in (0.1, 0.5, 0.9):
        on = a * math.sin((1 - fraction) * arc) + b * math.sin(fraction * arc)
        on /= math.sin(arc)
        for metres, expected in ((0.0, RIVER), (9.9, RIVER), (10.1, 0), (-9.9, RIVER)):
            angle = metres / radius
            point = on * math.cos(angle) + normal * math.sin(angle)
            lon = math.degrees(math.atan2(point[1], point[0]))
            lat = math.degrees(math.asin(point[2]))
            category, _ = conditioner.sample(np.array(lon), np.array(lat))
            assert category == expected, (fraction, metres)
    assert conditioner.sample(*map(np.array, ends[0]))[0] == RIVER


@pytest.mark.usefixtures("undisplaced")
@pytest.mark.parametrize("face_point", [(45.0, 0.0), (0.0, 90.0), (45.0, 35.26438968)])
def test_spherical_footprints_are_seam_and_pole_independent(face_point):
    radius = 20000.0
    base = dry(world("sphere", radius_m=radius))
    lon, lat = map(math.radians, face_point)
    centre = np.array([math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat)])
    east = np.array([-math.sin(lon), math.cos(lon), 0.0])
    north = np.cross(centre, east)
    vertices = []
    for dx, dy in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        point = centre + (dx * east + dy * north) * 100 / radius
        vertices.append(tuple(map(float, point / np.linalg.norm(point))))
    lake = fine.WaterFootprint("lake:a", "lake", tuple(vertices), 150.0, "+x:0:0:0")
    conditioner = WaterConditioner(base, refined(base, footprints=[lake]))
    for direction in (east, north, -east, -north):
        for metres, wet, changed in ((99, True, True), (200, False, True), (240, False, False)):
            point = centre + direction * metres / radius
            point /= np.linalg.norm(point)
            x = np.array(math.degrees(math.atan2(point[1], point[0])))
            y = np.array(math.degrees(math.asin(point[2])))
            assert (conditioner.sample(x, y)[0] == LAKE) == wet
            assert (conditioner.apply(x, y, np.ones(())) < 1) == changed


@pytest.mark.parametrize("kind", ["river", "lake"])
def test_unrepresentable_depth_is_rejected(kind):
    base = dry()
    feature = river("river:a", [(100, 100), (200, 100)], [50.0, 0.001])
    lake = square("lake:a", "lake", 100, 100, 100, 0.001)
    water_model = refined(base, [feature]) if kind == "river" else refined(base, footprints=[lake])
    with pytest.raises(ValueError, match="too low"):
        WaterConditioner(base, water_model)


@pytest.mark.usefixtures("undisplaced")
def test_wide_world_outlet_is_conditioned_as_river_up_to_the_map_edge():
    base = dry()
    outlet = replace(
        river("world-outlet:a", [(500, 500), (0, 500)], [150.0, 150.0]), kind="world-outlet"
    )
    conditioner = WaterConditioner(base, refined(base, [outlet]))
    x = np.array([0.0, 250.0, 500.0])
    category, _ = assert_submerged(base, conditioner, x, np.full(3, 500.0), np.ones(3))
    assert category.tolist() == [RIVER] * 3


def test_zero_width_roots_are_dry_and_foreign_models_are_rejected():
    base = dry()
    assert {f.kind for f in base.features} == {"world-outlet"}
    x, y = grid(count=65)
    height = np.ones_like(x)
    assert np.array_equal(WaterConditioner(base).apply(x, y, height), height)
    with pytest.raises(ValueError, match="different hydrology model"):
        WaterConditioner(backbone(), refined(base))


def wet_component(conditioner, start, size):
    """One-metre pixels reachable over water from the one holding `start`."""
    centre = np.arange(size) + 0.5
    wet = conditioner.sample(*np.meshgrid(centre, centre))[0] > 0
    seen = np.zeros_like(wet)
    seen[int(start[1]), int(start[0])] = wet[int(start[1]), int(start[0])]
    while True:
        grown = seen.copy()
        grown[1:] |= seen[:-1]
        grown[:-1] |= seen[1:]
        across = grown.copy()
        across[:, 1:] |= grown[:, :-1]
        across[:, :-1] |= grown[:, 1:]
        across &= wet
        if np.array_equal(across, seen):
            return seen
        seen = across


@pytest.mark.parametrize("seed,boundary", [(1, "bounded"), (2, "bounded"), (3, "wrap_x")])
def test_lake_and_its_visible_outlet_river_are_one_wet_component(seed, boundary):
    definition = world(width_m=1000, height_m=1000, boundary=boundary)
    base = backbone(replace(definition, seed=seed), min_river_area_m2=1)
    # Every cell but one of an edge row is a deep basin, so the lake has a single spill.
    mesh = base.mesh
    ground = np.where(mesh.boundary, 200.0, 100.0)
    ground[np.flatnonzero(mesh.boundary)[seed]] = 160.0
    base = routed(base, ground)
    details, spills = fine._coarse_lake_outlets(base)
    lake = next(iter(details.values()))
    spill = next(s for s in spills if s.feature_id == lake.outlet_feature_id)
    moved = Displacement(base)
    carried = np.array((spill.geometry[0], np.asarray(spill.geometry[-2:]).mean(axis=0)))
    start, end = np.stack(moved.positions(moved.real(carried)), axis=1)
    seen = wet_component(WaterConditioner(base), start, 1000)
    assert WaterConditioner(base).sample(*start)[0] == LAKE
    assert seen[int(end[1]), int(end[0])]


@pytest.mark.usefixtures("undisplaced")
def test_fine_lake_and_its_visible_outlet_river_are_one_wet_component():
    definition = world(width_m=2400, height_m=2400, overview_resolution=8)  # 150 m child cells
    base = backbone(definition, min_river_area_m2=1)
    parent = next(p for p in fine.root_cells(base) if p.anchor is not None)
    ground = np.full(16, parent.surface_m + 20)
    ground[0] = parent.surface_m - 10
    patch = fine.refine_patch(base, replace(parent, footprints=()), ground)
    lake = next(f for f in patch.features if f.kind == "lake")
    spill = next(f for f in patch.features if f.feature_id == lake.outlet_feature_id)
    conditioner = WaterConditioner(base, refined(base, patch.features, patch.footprints))
    shore = next(s for s in patch.footprints if s.feature_id == lake.feature_id)
    seen = wet_component(conditioner, np.mean(shore.vertices, axis=0), 2400)
    end = np.asarray(spill.geometry[-2:]).mean(axis=0)
    assert seen[int(end[1]), int(end[0])]
