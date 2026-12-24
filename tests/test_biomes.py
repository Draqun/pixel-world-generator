"""region-export --biomes: slope, moisture and biomes, with one pixel of context."""

import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from pixel_world import biomes
from pixel_world.biomes import (
    DESERT,
    FOREST,
    GRASSLAND,
    ROCK,
    SAVANNA,
    SNOW,
    STEPPE,
    TUNDRA,
    WATER,
    WATER_REACH_M,
    WET_MOISTURE,
    WETLAND,
    FreshWater,
    _moisture,
    bands_at,
    classify,
    climate,
    encode_slope,
    fresh_water,
    moisture_at,
    overview_layers,
    region_layers,
    shore_noise,
    slope_degrees,
    snow_at,
    water_proximity,
    wetland_shore,
)
from pixel_world.cli import main
from pixel_world.conditioning import _closest, _directions, water_model
from pixel_world.overview import generate_overview
from pixel_world.png import read_png
from pixel_world.region_water import generate_region_water
from pixel_world.regional import Region, _carrier, _positions, _terrain_field, generate_region
from pixel_world.water_refinement import WaterFootprint, query_water
from pixel_world.world_overview_water import draw_major_water, major_water
from pixel_world.writer import (
    create_project,
    load_project,
    write_biome_overview,
    write_overview,
    write_region,
)
from test_output_readmes import assert_file_table
from test_regional import hashes
from test_world_terrain_water import (
    NORTH,
    SEAM,
    disabled,
    make,
    overview_samples,
    positions,
    region_on,
    whole_world,
)

WORLDS = {
    "flat": (make("flat", seed=7), Region(2656, 1424, 48, 40)),
    "eroded": (make("flat", seed=7, erosion=2), Region(2656, 1424, 48, 40)),
    "wrap join": (make("wrap", seed=4), Region(4004 - 24, 2848, 48, 40)),
    "cube edge": (make("sphere", seed=4), Region(-24, -20, 48, 40, *SEAM)),
    "pole": (make("sphere", seed=4), Region(-24, -20, 48, 40, *NORTH)),
}


def export(path, world, region, **kwargs):
    if not path.exists():
        create_project(path, world)
    return write_region(path, world, region, **kwargs)


def slope(world, region):
    return layers(world, region)["slope.png"]


def reference(world, region, west=1, east=1, north=1, south=1):
    """NumPy's differences (one-sided at array ends) over a wider export, cropped."""
    wide = replace(
        region,
        x_m=region.x_m - west,
        y_m=region.y_m - north,
        width=region.width + west + east,
        height=region.height + north + south,
    )
    height = generate_region(world, wide) * (world.height_range_m / 65535)
    down, right = np.gradient(height)
    angle = np.degrees(np.arctan(np.hypot(right, down)))
    return encode_slope(angle[north : north + region.height, west : west + region.width])


def test_flat_ground_is_level_and_a_one_in_one_ramp_is_45_degrees():
    assert not slope_degrees(np.full((5, 6), 7.0)).any()
    ramp = np.tile(np.arange(6.0), (5, 1))
    assert slope_degrees(ramp) == pytest.approx(45)
    assert slope_degrees(ramp.T) == pytest.approx(45)
    ramp[:, 0] = np.nan  # no neighbour beyond a world edge: one-sided
    assert slope_degrees(ramp) == pytest.approx(45)
    assert encode_slope(np.array([0.0, 45.0, 90.0])).tolist() == [0, 128, 255]


@pytest.mark.parametrize("name", WORLDS)
def test_region_edges_are_not_special(name):
    world, region = WORLDS[name]
    assert np.array_equal(slope(world, region), reference(world, region))


@pytest.mark.parametrize("name", WORLDS)
def test_tiles_and_overlapping_requests_equal_the_whole(name):
    world, region = WORLDS[name]
    whole = slope(world, region)
    for top in (20, 0):  # reverse request order
        for left in (24, 0):
            tile = replace(region, x_m=region.x_m + left, y_m=region.y_m + top, width=24, height=20)
            assert np.array_equal(slope(world, tile), whole[top : top + 20, left : left + 24])
    shifted = replace(region, x_m=region.x_m + 7, y_m=region.y_m + 5, width=30, height=30)
    assert np.array_equal(slope(world, shifted), whole[5:35, 7:37])


@pytest.mark.parametrize(
    "x, y, margins",
    [
        (0, 0, {"west": 0, "north": 0}),
        (4004 - 32, 4004 - 32, {"east": 0, "south": 0}),
    ],
)
def test_real_world_edges_use_one_sided_differences(x, y, margins):
    world, region = make("flat", seed=7), Region(x, y, 32, 32)
    kept, step = {}, biomes.ROCK_STEP_M
    ringed, category, water = generate_region_water(world, region, margin=step, kept=kept)
    found = region_layers(world, region, ringed, category, water, kept)
    assert np.array_equal(found["slope.png"], reference(world, region, **margins))
    # The natural ground has the same edges: whatever lies beyond them changes no biome.
    beyond = slice(step) if y == 0 else slice(-step, None)
    kept["natural"][beyond] = kept["natural"][:, beyond] = 9.0
    again = region_layers(world, region, ringed, category, water, kept)
    assert np.array_equal(found["biome.png"], again["biome.png"])


def test_wrapped_edges_wrap():
    world = make("wrap", seed=4)
    west, east = Region(0, 2848, 16, 16), Region(4004, 2848, 16, 16)
    assert np.array_equal(slope(world, west), slope(world, east))
    assert np.array_equal(slope(world, west), reference(world, west))


def test_the_largest_region_keeps_its_context_outside_the_budget():
    world, region = make("flat", seed=7), Region(1000, 1000, 1024, 1024)
    assert slope(world, region).shape == (1024, 1024)


@pytest.mark.parametrize("name", WORLDS)
def test_context_leaves_the_region_untouched(name):
    world, region = WORLDS[name]
    ringed = generate_region(world, region, margin=1)
    assert np.array_equal(ringed[1:-1, 1:-1], generate_region(world, region))


@pytest.mark.parametrize("name", ["flat", "cube edge"])
@pytest.mark.parametrize("water", ["auto", "none"])
def test_biomes_add_slope_and_leave_every_other_layer(tmp_path, name, water):
    world, region = WORLDS[name]
    plain = export(tmp_path / "world", world, region, water=water)
    before = hashes(plain)
    added = export(tmp_path / "world", world, region, water=water, biomes=True)
    assert added != plain and hashes(plain) == before
    after = hashes(added)
    added_files = {"slope.png", "moisture.png", "biome.png", "biome-preview.png"}
    assert set(after) - set(before) == added_files
    for file in set(before) - {"metadata.json", "README.md"}:
        assert after[file] == before[file], file
    assert np.array_equal(read_png(added / "slope.png")[0], slope(world, region))
    assert np.array_equal(read_png(added / "moisture.png")[0], moisture(world, region))
    meta = json.loads((added / "metadata.json").read_bytes())
    assert meta.pop("slope")["layer"] == "slope.png"
    assert meta.pop("moisture")["layer"] == "moisture.png"
    assert meta.pop("biome")["layer"] == "biome.png"
    original = json.loads((plain / "metadata.json").read_bytes())
    assert meta.pop("omitted_layers") == [
        name for name in original.pop("omitted_layers") if name != "biomes"
    ]
    assert meta.pop("season") == "spring"
    assert meta == original
    assert "degrees = value / 255 * 90" in assert_file_table(added)
    assert "moisture.png" in assert_file_table(added)
    assert "slope.png" not in assert_file_table(plain)


def test_identical_inputs_give_identical_files(tmp_path):
    world, region = WORLDS["flat"]
    first, second = (
        export(tmp_path / name, world, region, biomes=True) for name in ("first", "second")
    )
    assert hashes(first) == hashes(second)


def test_world_without_hydrology_fails_before_writing(capsys, tmp_path):
    path = tmp_path / "world"
    create_project(path, disabled(make("flat", seed=7)))
    before = hashes(path)
    args = ["region-export", "--project", str(path), "--x", "0", "--y", "0", "--biomes"]
    with pytest.raises(SystemExit):
        main(args)
    assert "without hydrology" in capsys.readouterr().err
    assert hashes(path) == before and not (path / "regions").exists()


def test_command_exports_biome_layers(capsys, tmp_path):
    path = tmp_path / "world"
    create_project(path, make("flat", seed=7))
    args = ["region-export", "--project", str(path), "--x", "0", "--y", "0"]
    assert main([*args, "--width", "16", "--height", "16", "--biomes"]) == 0
    directory = json.loads(capsys.readouterr().out)["directory"]
    assert read_png(f"{directory}/slope.png")[0].shape == (16, 16)
    assert read_png(f"{directory}/moisture.png")[0].shape == (16, 16)


def layers(world, region, season="spring"):
    kept = {}
    margin = biomes.ROCK_STEP_M
    ringed, category, water = generate_region_water(world, region, margin=margin, kept=kept)
    return region_layers(world, region, ringed, category, water, kept, season)


def moisture(world, region):
    return layers(world, region)["moisture.png"]


# Regions with lake and river water; the last two cross the wrap join and a cube edge.
WET = {
    "flat": (make("flat", seed=7), Region(3424, 528, 96, 80)),
    "eroded": (make("flat", seed=7, erosion=2), Region(3424, 528, 96, 80)),
    "wrap": (make("wrap", seed=4), Region(1808, 2384, 96, 80)),
    "sphere": (make("sphere", seed=4), Region(-48, -40, 96, 80, 55.5, -15.1)),
    "wrap join": (make("wrap", seed=5), Region(4004 - 48, 3744, 96, 80)),
    "cube edge": (make("sphere", seed=4), Region(-48, -40, 96, 80, 45.0, 10.5708)),
}


def brute_distance(world, points, features, footprints):
    """Every river segment and lake edge against every point, without index, copies or fans.

    Courses are cut at the sea: an end under it moves to the shore, found by halving.
    """
    sphere = world.geometry == "sphere"
    radius = world.radius_m if sphere else None
    period = world.width_m if world.boundary == "wrap_x" else None
    shifts = (-period, 0.0, period) if period else (0.0,)

    def carried(geometry, river):
        line = np.asarray(geometry, dtype=float)
        if sphere:
            return _directions(line[:, 0], line[:, 1]) if river else line[:, :3]
        line = line[:, :2].copy()
        if period:
            line[:, 0] = np.unwrap(line[:, 0], period=period)
        return line

    def inside(at, ring):
        sides = []
        for a, b in zip(ring, np.roll(ring, -1, axis=0), strict=True):
            if sphere:
                sides.append(at @ np.cross(a, b))
            else:
                step, away = b - a, at - a
                sides.append(step[0] * away[:, 1] - step[1] * away[:, 0])
        sides = np.asarray(sides)
        within = (sides >= -1e-12).all(axis=0) | (sides <= 1e-12).all(axis=0)
        return within & (at @ ring.mean(axis=0) > 0) if sphere else within

    seas = [carried(s.vertices, False) for s in footprints if s.kind == "sea"]

    def under_sea(at):
        wet = np.zeros(len(at), dtype=bool)
        for ring in seas:
            low, high = ring.min(axis=0), ring.max(axis=0)
            for shift in shifts:
                moved = at + (shift, 0.0) if period else at
                pad = 0.01 if sphere else 0.0  # an arc bulges beyond the box of its corners
                near = np.flatnonzero(((moved >= low - pad) & (moved <= high + pad)).all(axis=1))
                wet[near[inside(moved[near], ring)]] = True
        return wet

    courses = [
        (line[k], line[k + 1], f.width_m / 2)
        for f in features
        if f.kind in ("river", "world-outlet") and f.width_m > 0
        for line in [carried(f.geometry, True)]
        for k in range(len(line) - 1)
    ]
    ends = np.array([(a, b) for a, b, _ in courses])
    half = np.array([h for _, _, h in courses])
    wet = under_sea(ends.reshape(-1, ends.shape[-1])).reshape(-1, 2)
    row = np.flatnonzero(wet.sum(axis=1) == 1)
    end = wet[row, 1].astype(int)
    dry, under = ends[row, 1 - end], ends[row, end]
    for _ in range(32):
        middle = dry + under
        middle /= np.linalg.norm(middle, axis=1, keepdims=True) if sphere else 2
        sunk = under_sea(middle)[:, None]
        dry, under = np.where(sunk, dry, middle), np.where(sunk, middle, under)
    ends[row, end] = under
    kept = ~wet.all(axis=1)
    courses = list(zip(ends[kept, 0], ends[kept, 1], half[kept], strict=True))

    best = np.full(len(points), WATER_REACH_M)
    for shift in shifts:
        moved = points + (shift, 0.0) if period else points
        for a, b, half in courses:
            gap = _closest(moved, a, b, radius)[0] - half
            best = np.minimum(best, np.maximum(gap, 0))
        for shape in footprints:
            if shape.kind == "lake":
                ring = carried(shape.vertices, False)
                for a, b in zip(ring, np.roll(ring, -1, axis=0), strict=True):
                    best = np.minimum(best, _closest(moved, a, b, radius)[0])
                for part in shape.convex:
                    best[inside(moved, carried(part, False))] = 0
    return best


@pytest.mark.parametrize("name", WET)
def test_water_distance_matches_brute_force_over_a_wider_query(name):
    world, region = WET[name]
    base, cells = water_model(world)
    water = generate_region_water(world, region)[2]
    carrier = _carrier(base.displacement, world, region)[0]
    points = carrier.reshape(-1, carrier.shape[-1])
    backbone, finer = fresh_water(world, cells, water)
    found = np.minimum(backbone.distance_m(points), finer.distance_m(points))

    everything = query_water(base, whole_world(world, base), cells)
    features = {f.feature_id: f for c in cells for f in c.inherited}
    features |= {f.feature_id: f for f in everything.features}
    shapes = [s for c in cells for s in c.footprints] + list(everything.footprints)
    expected = brute_distance(world, points, features.values(), shapes)
    # Curved rivers reach a shore at a slant, where rounding moves the cut along them by a micron.
    assert np.allclose(found, expected, rtol=0, atol=1e-5)
    assert (found == 0).any() and ((found > 0) & (found < WATER_REACH_M)).any()


def stream(*points, width=4.0, kind="river"):
    return SimpleNamespace(kind=kind, geometry=points, width_m=width)


def test_sea_and_dry_connections_are_not_fresh_water():
    world = make("flat", seed=7)
    ring = ((100.0, 100.0), (200.0, 100.0), (200.0, 200.0), (100.0, 200.0))
    sea = WaterFootprint("sea", "sea", ring, 80.0, "a")
    dry = stream((100.0, 100.0), (200.0, 200.0), width=0.0)
    points = np.array([(150.0, 150.0), (210.0, 150.0)])
    assert (fresh(world, [dry], [sea]).distance_m(points) == WATER_REACH_M).all()
    lake = replace(sea, kind="lake")
    assert fresh(world, footprints=[lake]).distance_m(points).tolist() == [0, 10]


def fresh(world, features=(), footprints=(), sea=()):
    return FreshWater(world, list(features), list(footprints), biomes._Areas(world, list(sea)))


def test_a_lake_of_several_convex_parts_has_one_shore():
    world = make("flat", seed=7)
    # A U whose parts overlap a little, as those of new lakes do; the second turns the other way.
    ring = ((0, 0), (90, 0), (90, 90), (60, 90), (60, 30), (30, 30), (30, 90), (0, 90))
    parts = (
        ((0, 0), (90, 0), (90, 31), (0, 31)),
        ((0, 30), (0, 90), (30, 90), (30, 30)),
        ((60, 30), (90, 30), (90, 90), (60, 90)),
    )
    ring, *parts = (tuple((100.0 + x, 100.0 + y, 0.0) for x, y in r) for r in (ring, *parts))
    lake = WaterFootprint("lake", "lake", ring, 100.0, "a", tuple(parts))
    points = 100.0 + np.array([(15, 30.5), (75, 30), (45, 10), (45, 80), (40, 50), (100, 60)])
    found = fresh(world, footprints=[lake]).distance_m(points)
    assert found == pytest.approx([0, 0, 0, 15, 10, 10])


def test_a_course_ends_at_the_shore():
    world = make("flat", seed=7)
    ring = ((100.0, 0.0), (400.0, 0.0), (400.0, 200.0), (100.0, 200.0))
    sea = WaterFootprint("sea", "sea", ring, 80.0, "a")
    river = stream((0.0, 100.0), (150.0, 100.0), (300.0, 100.0))
    points = np.array([(50.0, 110.0), (130.0, 100.0), (260.0, 100.0)])
    found = fresh(world, [river], sea=[sea]).distance_m(points)
    assert found == pytest.approx([8, 28, WATER_REACH_M])


def test_water_reaches_across_the_wrap_join():
    world = make("wrap", seed=4)
    river = stream((3990.0, 50.0), (10.0, 50.0))
    ring = ((3994.0, 200.0), (14.0, 200.0), (14.0, 220.0), (3994.0, 220.0))
    lake = WaterFootprint("lake", "lake", ring, 100.0, "a")
    water = fresh(world, [river], [lake])
    points = np.array([(0.0, 80.0), (4000.0, 80.0), (4004.0, 80.0), (4003.0, 210.0), (1.0, 210.0)])
    assert water.distance_m(points) == pytest.approx([28, 28, 28, 0, 0])
    assert water.distance_m(np.array([(30.0, 210.0), (3980.0, 210.0)])) == pytest.approx([16, 14])


def test_nearness_falls_from_one_at_the_water_to_nothing_at_the_reach():
    assert water_proximity(np.array([0.0, 64.0, 128.0])).tolist() == [1, 0.25, 0]


def test_climate_is_pinned():
    base, _ = water_model(make("flat", seed=7))
    x, y = np.meshgrid(np.linspace(0, 4004, 32), np.linspace(0, 4004, 32))
    raster = np.rint(climate(base, np.stack((x.ravel(), y.ravel()), axis=1)) * 255).astype(np.uint8)
    assert (
        sha256(raster.tobytes()).hexdigest()
        == "6469c4d75eca4ba2f928f06bcb7e4e1de796ba8b30eb5ad285e5a9809d3e4692"
    )


def test_a_wide_river_reaches_past_its_centreline():
    world = make("flat", seed=7)
    river = stream((1000.0, 1000.0), (3000.0, 1000.0), width=600.0)
    points = np.array([(2000.0, 1200.0), (2000.0, 1400.0)])
    assert fresh(world, [river]).distance_m(points) == pytest.approx([0, 100])


def test_world_outlet_rivers_are_fresh_water():
    river = stream((100.0, 100.0), (200.0, 100.0), kind="world-outlet")
    found = fresh(make("flat", seed=7), [river]).distance_m(np.array([(150.0, 112.0)]))
    assert found == pytest.approx([10])


def test_the_middle_of_a_long_arc_is_found_on_an_earth_sized_sphere():
    world = replace(make("sphere", seed=4), radius_m=6_371_000.0)
    river = stream((-1.0, 0.0), (1.0, 0.0))  # its middle is 970 m outside the chord
    found = fresh(world, [river]).distance_m(_directions(np.array([0.0]), np.array([0.0])))
    assert found == pytest.approx([0])


def test_the_far_side_of_the_globe_is_not_inside_a_collapsed_polygon():
    world = make("sphere", seed=4)
    lon, lat = np.array([-80.0, 0.0, 80.0]), np.zeros(3)
    ring = tuple(map(tuple, _directions(lon, lat).tolist()))
    areas = biomes._Areas(world, [WaterFootprint("lake", "lake", ring, 0.0, "a")])
    points = _directions(np.array([0.0, 120.0]), np.zeros(2))
    assert areas.contain(points).tolist() == [True, False]


def test_finer_water_fades_out_at_an_overview_anchor(monkeypatch):
    world = make("flat", seed=7)
    base, _ = water_model(world)
    monkeypatch.setattr(biomes, "climate", lambda base, points: np.zeros(len(points)))
    monkeypatch.setattr(biomes, "DRYNESS_WEIGHT", 0.0)
    monkeypatch.setattr(biomes, "shore_noise", lambda base, points, near: np.zeros(len(points)))
    anchor = 1501.5  # the centre of overview cell (1, 1): 1001 m apart
    x = anchor + np.array([0.0, 0.25, 1.0, 40.0])
    y = np.full(4, anchor)
    points = np.stack((x, y), axis=1)
    none = fresh(world)
    river = stream((anchor - 100, anchor + 10), (anchor + 100, anchor + 10))
    finer = fresh(world, [river])
    near = water_proximity(np.array([8.0]))[0] * biomes.WATER_WEIGHT
    assert moisture_at(base, (none, finer), x, y, points) == pytest.approx(
        [0, near / 4, near, near]
    )
    assert moisture_at(base, (finer, none), x, y, points) == pytest.approx([near] * 4)


@pytest.mark.parametrize("world", [make("flat", seed=7), make("wrap", seed=4), make("flat")])
def test_moisture_at_overview_anchors_needs_backbone_water_only(world):
    base, cells = water_model(world)
    backbone = fresh_water(world, cells, None)
    finer_near = 0
    for column in range(4):
        for row in range(4):
            region = Region(column * 1001 + 498, row * 1001 + 498, 5, 5)
            water = generate_region_water(world, region)[2]
            x = np.array([region.x_m + 2.5])
            y = np.array([region.y_m + 2.5])
            points = base.displacement.carrier(x, y)
            expected = np.rint(moisture_at(base, backbone, x, y, points) * 255)
            assert moisture(world, region)[2, 2] == expected[0]
            both = fresh_water(world, cells, water)
            finer_near += both[1].distance_m(points)[0] < both[0].distance_m(points)[0]
    assert finer_near


POLE = (make("sphere", seed=4), Region(-48, -40, 96, 80, *NORTH))


@pytest.mark.parametrize("world, region", [*WET.values(), POLE], ids=[*WET, "pole"])
def test_moisture_does_not_depend_on_the_requested_rectangle(world, region):
    whole = moisture(world, region)
    for top in (40, 0):  # reverse request order
        for left in (48, 0):
            tile = replace(region, x_m=region.x_m + left, y_m=region.y_m + top, width=48, height=40)
            assert np.array_equal(moisture(world, tile), whole[top : top + 40, left : left + 48])
    shifted = replace(region, x_m=region.x_m + 7, y_m=region.y_m + 5, width=64, height=64)
    assert np.array_equal(moisture(world, shifted), whole[5:69, 7:71])


def test_a_region_wider_than_a_noise_batch_equals_its_tiles():
    world, region = make("flat", seed=7), Region(2400, 1424, 512, 40)
    whole = layers(world, region)
    for left in range(0, 512, 128):
        tile = layers(world, replace(region, x_m=region.x_m + left, width=128))
        for name in ("moisture.png", "biome.png"):
            assert np.array_equal(tile[name], whole[name][:, left : left + 128]), name


def test_both_sides_of_the_wrap_join_agree():
    world, region = WET["wrap join"]
    west = replace(region, x_m=0, width=48)
    assert np.array_equal(moisture(world, west), moisture(world, region)[:, 48:])


@pytest.mark.parametrize("kind", ["flat", "wrap", "sphere"])
def test_climate_joins_itself_and_is_coordinate_keyed(kind):
    world = make(kind, seed=4)
    base, _ = water_model(world)
    x, y = positions(world, Region(0, 0, 40, 40, *(SEAM if kind == "sphere" else ())))
    points = base.displacement.points(*(np.ravel(v) for v in np.broadcast_arrays(x, y)))
    values = climate(base, points)
    assert ((values >= 0) & (values <= 1)).all()
    assert np.array_equal(values[::-1], climate(base, points[::-1]))
    if kind == "wrap":
        assert climate(base, points + (world.width_m, 0.0)) == pytest.approx(values, abs=1e-9)


def test_climate_has_its_own_stream(tmp_path, monkeypatch):
    world, region = WORLDS["flat"]
    first = export(tmp_path / "first", world, region, biomes=True)
    monkeypatch.setattr(biomes, "CLIMATE_STREAM", "world.biomes.other")
    second = export(tmp_path / "second", world, region, biomes=True)
    changed = {name for name, value in hashes(first).items() if hashes(second)[name] != value}
    assert "moisture.png" in changed
    climate_fed = {"moisture.png", "biome.png", "biome-preview.png"}
    assert changed <= climate_fed | {"metadata.json", "README.md"}


def test_every_sample_has_one_biome_in_the_recorded_order():
    def one(
        water=0,
        natural=0.0,
        snow=False,
        shore=False,
        moisture=0.5,
        tundra=False,
        warm=False,
        hot=False,
    ):
        values = (water, natural, snow, shore, moisture, tundra, warm, hot)
        return int(classify(*(np.array([v]) for v in values))[0])

    everything = {"natural": 40.0, "snow": True, "shore": True, "moisture": 1.0}
    assert [one(water=code, **everything) for code in (1, 2, 3)] == [WATER] * 3
    assert one(**everything) == ROCK
    assert one(**everything | {"natural": 0.0}) == SNOW
    wet = {"shore": True, "moisture": 0.6, "natural": 6.99}
    assert one(**wet) == WETLAND
    assert one(**wet | {"shore": False}) == FOREST
    assert one(**wet | {"natural": 7.0}) == ROCK  # before the wetland limit of 10 degrees
    assert one(**wet | {"moisture": 0.5999}) == GRASSLAND
    assert one(natural=7.0) == ROCK
    assert one(natural=6.99) == GRASSLAND
    assert one(moisture=0.6) == FOREST
    cold = {"tundra": True}
    assert one(water=1, **cold) == WATER
    assert one(natural=15.0, **cold) == ROCK
    assert one(snow=True, **cold) == SNOW
    assert one(**wet | cold) == WETLAND  # bog
    assert one(moisture=1.0, **cold) == TUNDRA
    assert one(**cold) == TUNDRA
    dry = {"warm": True, "hot": True, "moisture": 0.0}
    assert one(**dry | {"moisture": 0.2999}) == DESERT
    assert one(**dry | {"moisture": 0.3}) == SAVANNA
    assert one(**dry | {"moisture": 0.5999}) == SAVANNA
    assert one(**dry | {"moisture": 0.6}) == FOREST
    assert one(moisture=0.3, warm=True) == STEPPE
    assert one(moisture=0.0) == STEPPE  # not warm enough for desert
    assert [one(moisture=m) for m in (0.4199, 0.42)] == [STEPPE, GRASSLAND]
    assert one(water=1, **dry) == WATER
    assert one(natural=15.0, **dry) == ROCK
    assert one(snow=True, **dry) == SNOW
    assert one(tundra=True, **dry) == TUNDRA


def test_a_surface_exactly_at_the_limit_over_16_metres_is_rock():
    step = biomes.ROCK_STEP_M
    assert (2 * step, biomes.ROCK_SLOPE_DEG) == (16, 7.0)
    for degrees, expected in ((7.0, ROCK), (6.999, GRASSLAND)):
        rise = 2 * step * np.tan(np.radians(degrees))
        height = np.tile(np.linspace(0, rise, 2 * step + 1), (2 * step + 1, 1))
        natural = slope_degrees(height, step)
        dry, no = np.zeros((1, 1), np.uint8), np.zeros((1, 1), bool)
        damp = np.full((1, 1), 0.5)
        assert classify(dry, natural, no, no, damp, no, no, no)[0, 0] == expected


def test_fine_noise_alone_is_not_rock():
    step = biomes.ROCK_STEP_M
    height = np.random.default_rng(1).random((64 + 2 * step, 64 + 2 * step)) * 0.6
    metre = slope_degrees(height)
    assert (metre >= biomes.ROCK_SLOPE_DEG).mean() > 0.3
    assert slope_degrees(height, step).max() < biomes.ROCK_SLOPE_DEG / 2


@pytest.mark.parametrize(
    "kind, x, y",
    [("flat", 3, 100), ("flat", 2000, 4000), ("wrap", 3, 100), ("wrap", 4003, 2000)],
    ids=["west edge", "south edge", "west of the join", "east of the join"],
)
def test_rock_reads_one_slope_for_overview_and_region_at_edges_and_the_join(kind, x, y):
    world, step, kept = make(kind, seed=7), biomes.ROCK_STEP_M, {}
    generate_region(world, Region(x, y, 1, 1), margin=step, kept=kept)
    natural = biomes._within_world(world, Region(x, y, 1, 1), kept["natural"].copy())
    expected = slope_degrees(natural * world.height_range_m, step)[0, 0]
    found = biomes._natural_slope_around(world, np.array([x + 0.5]), np.array([y + 0.5]))
    assert found[0] == pytest.approx(expected, abs=1e-9) and np.isfinite(found[0])


@pytest.mark.parametrize("lon, lat", [(30.0, 89.9), (180.0, -89.99), (-180.0, 10.0)])
def test_rock_neighbours_lie_16_metres_apart_past_poles_and_the_seam(lon, lat):
    world, step = make("sphere", seed=4), biomes.ROCK_STEP_M
    east = np.array((0.0, -step, step, 0.0, 0.0))  # centre, west, east, north, south
    south = np.array((0.0, 0.0, 0.0, -step, step))
    first, second = _positions(world, Region(0, 0, 1, 1, lon, lat), east, south)
    moved = water_model(world)[0].displacement
    carrier, detail = moved.carrier_and_detail(first, second)
    points = moved.positions(carrier), moved.positions(detail)
    height = _terrain_field(world, first, second, *points) * world.height_range_m
    expected = np.degrees(np.arctan(np.hypot(height[2] - height[1], height[4] - height[3]) / 16))
    found = biomes._natural_slope_around(world, np.array([lon]), np.array([lat]))
    assert found[0] == pytest.approx(expected, abs=1e-6)


def test_preview_shades_land_alike_in_every_row_batch():
    biome = np.full((130, 4), GRASSLAND, dtype=np.uint8)
    biome[:, 0] = WATER
    height = np.tile(np.arange(6.0), (132, 1))
    image = biomes.biome_preview(biome, height)
    assert (image[:, 0] == biomes.COLOURS[WATER]).all()
    assert (image == image[:1]).all() and (image[0, 1] != biomes.COLOURS[GRASSLAND]).any()


def test_savanna_steppe_grassland_and_desert_have_their_own_colours():
    ids = np.array([[SAVANNA, STEPPE, GRASSLAND, DESERT]], dtype=np.uint8)
    level = np.full((3, 6), 10.0)
    expected = [[186, 168, 66], [206, 206, 150], [182, 196, 118], [222, 198, 140]]
    assert biomes.biome_preview(ids, level)[0].tolist() == expected


def test_a_tie_in_the_coarse_preview_goes_to_the_kind_listed_first():
    ids = np.full((5, 7), WATER, dtype=np.uint8)
    ids[2, 2:5] = SAVANNA, STEPPE, STEPPE
    ids[1, 2:5] = SAVANNA, SAVANNA, STEPPE  # three of each around the middle
    assert biomes._calm(ids, False)[2, 3] == SAVANNA


def test_wetland_widens_with_the_climate_within_the_water_reach():
    near = water_proximity(np.array([31.9, 32.1, 51.9, 52.1, 0.0, 63.9, 64.1]))
    dampness = np.array([0.6, 0.6, 0.7, 0.7, 0.4, 1.0, 1.0])
    found = wetland_shore(near, dampness, np.zeros(7))
    assert found.tolist() == [True, False, True, False, False, True, False]


def test_the_ground_widens_and_breaks_the_wetland_strip():
    base, _ = water_model(make("flat", seed=7))
    x = np.arange(0.0, 4000.0, 4.0)
    points = np.stack((x, np.full(x.size, 1000.0)), axis=1)

    noise = shore_noise(base, points, np.ones(x.size))

    def wet_at(distance_m, damp=0.6):
        near = water_proximity(np.full(x.size, distance_m))
        return wetland_shore(near, np.full(x.size, damp), noise)

    assert 0 < wet_at(1.0).mean() < 1  # breaks off
    assert wet_at(48.0).any()  # and passes its width without noise
    assert 0 < wet_at(100.0, damp=1.0).mean() < 0.3  # the noise, not a limit, ends the widest strip


def test_the_ground_widens_and_breaks_the_wood_beside_water():
    base, _ = water_model(make("flat", seed=7))
    x = np.arange(0.0, 4000.0, 4.0)
    points = np.stack((x, np.full(x.size, 1000.0)), axis=1)
    noise = shore_noise(base, points, np.ones(x.size))

    def moisture_beside(distance_m):
        near = water_proximity(np.full(x.size, distance_m))
        return _moisture(np.full(x.size, 0.4), near, noise, 0.0)  # dry land

    def forest_at(distance_m):
        return moisture_beside(distance_m) >= WET_MOISTURE

    assert 0 < forest_at(0.5).mean() < 1  # breaks off, even at the water's edge
    assert forest_at(60.0).any()  # and reaches past the 37 m it has without noise
    assert (moisture_beside(10.0) >= moisture_beside(11.0)).all()
    assert (moisture_beside(WATER_REACH_M) == 0.4).all()
    assert (moisture_beside(0.0) == 0.8).all()  # the water itself stays whole


def test_wetland_has_its_own_stream(monkeypatch):
    world, region = WET["flat"]
    monkeypatch.setattr(biomes, "ROCK_SLOPE_DEG", 90.0)  # else rock hides the wetland here
    first = layers(world, region)
    weight = biomes.WATER_WEIGHT
    monkeypatch.setattr(biomes, "WATER_WEIGHT", 0.0)  # else the noise shapes moisture beside water
    without_water = moisture(world, region)
    monkeypatch.setattr(biomes, "WETLAND_STREAM", "world.biomes.other")
    assert np.array_equal(moisture(world, region), without_water)
    monkeypatch.setattr(biomes, "WATER_WEIGHT", weight)
    assert not np.array_equal(layers(world, region)["biome.png"], first["biome.png"])


@pytest.mark.parametrize("name", WET)
def test_biomes_align_with_water_and_natural_ground(name):
    world, region = WET[name]
    kept, step = {}, biomes.ROCK_STEP_M
    ringed, category, water = generate_region_water(world, region, margin=step, kept=kept)
    assert np.array_equal(ringed, generate_region(world, region, margin=step))
    found = region_layers(world, region, ringed, category, water, kept)
    near = ringed[step - 1 : 1 - step, step - 1 : 1 - step]
    shaded = biomes.biome_preview(found["biome.png"], near * (world.height_range_m / 65535))
    assert np.array_equal(found["biome-preview.png"], shaded)
    biome = found["biome.png"]
    assert np.array_equal(biome == WATER, category != 0)
    assert biome.dtype == np.uint8 and set(np.unique(biome).tolist()) <= set(biomes.BIOMES)
    assert found["biome-preview.png"].shape == (region.height, region.width, 3)
    # The natural ground is relief and detail alone: what an uneroded world without water is.
    base, _ = water_model(world)
    carrier, detail = _carrier(base.displacement, world, region, step)
    moved = base.displacement
    at, detail_at = (moved.positions(p.reshape(-1, p.shape[-1])) for p in (carrier, detail))
    wide = replace(
        region,
        x_m=region.x_m - step,
        y_m=region.y_m - step,
        width=region.width + 2 * step,
        height=region.height + 2 * step,
    )
    first, second = np.broadcast_arrays(*positions(world, wide))
    expected = _terrain_field(world, first, second, at, detail_at)
    assert np.array_equal(kept["natural"], expected)
    assert np.array_equal(kept["carrier"], carrier[step:-step, step:-step])


def test_a_carved_bank_is_steep_but_no_rock():
    banks = 0
    for world, region in WET.values():
        found = layers(world, region)
        kept, step, limit = {}, biomes.ROCK_STEP_M, biomes.ROCK_SLOPE_DEG
        generate_region(world, region, margin=step, kept=kept)
        height = kept["natural"] * world.height_range_m
        gentle = slope_degrees(height, step) < limit
        carved = (found["slope.png"] > encode_slope(np.array(limit))) & gentle
        banks += carved.sum()
        assert not (found["biome.png"][carved] == ROCK).any()
    assert banks


@pytest.mark.parametrize("world, region", [*WET.values(), POLE], ids=[*WET, "pole"])
def test_biomes_do_not_depend_on_the_requested_rectangle(world, region):
    whole = layers(world, region)
    for top in (40, 0):
        for left in (48, 0):
            tile = replace(region, x_m=region.x_m + left, y_m=region.y_m + top, width=48, height=40)
            part = layers(world, tile)
            for name, values in part.items():
                assert np.array_equal(values, whole[name][top : top + 40, left : left + 48]), name


def test_water_layers_change_no_biome_byte(tmp_path):
    world, region = WET["flat"]
    first = export(tmp_path / "first", world, region, biomes=True)
    second = export(tmp_path / "second", world, region, biomes=True, water="none")
    for name in ("biome.png", "biome-preview.png"):
        assert (first / name).read_bytes() == (second / name).read_bytes()
    category = read_png(first / "water.png")[0]
    assert np.array_equal(read_png(first / "biome.png")[0] == WATER, category != 0)
    guide = assert_file_table(first)
    for legend in ("0 = water", "1 = grassland", "2 = forest", "3 = wetland", "4 = rock"):
        assert legend in guide
    meta = json.loads((first / "metadata.json").read_bytes())["biome"]
    assert meta["legend"]["5"] == "snow" and meta["thresholds"]["rock_slope_degrees"] == 7
    assert meta["legend"]["6"] == "desert" and meta["legend"]["7"] == "tundra"
    assert meta["legend"]["8"] == "savanna" and meta["legend"]["9"] == "steppe"
    assert "6 = desert, 7 = tundra, 8 = savanna, 9 = steppe" in guide
    assert meta["precedence"][2:6] == ["snow", "wetland", "tundra", "forest"]
    assert meta["precedence"][6:] == ["desert", "savanna", "steppe", "grassland"]
    assert meta["savanna"]["max_degrees"] == 30 and meta["steppe"]["max_moisture"] == 0.42
    assert meta["desert"]["max_moisture"] == 0.3 and meta["desert"]["max_degrees"] == 45
    assert meta["tundra"]["min_degrees"] == 56 and meta["tundra"]["offset_bound_degrees"] == 8


def snow_edge(base, north=True, **lines):
    """Latitude where snow starts, at every degree of longitude."""
    longitude = np.arange(-180.0, 180.0)
    latitude = np.arange(50.0, 90.0, 0.05) * (1 if north else -1)
    first, second = (v.ravel() for v in np.meshgrid(longitude, latitude))
    snow = snow_at(base, first, second, base.displacement.carrier(first, second), **lines)
    snow = snow.reshape(latitude.size, longitude.size)
    assert snow[-1].all() and not snow[0].any()
    return np.abs(latitude)[snow.argmax(axis=0)]


def test_both_caps_have_an_irregular_edge_within_the_bound():
    base, _ = water_model(make("sphere", seed=4))
    edges = [snow_edge(base, north) for north in (True, False)]
    for edge in edges:
        assert (np.abs(edge - 66.5) <= 10.05).all()
        assert np.ptp(edge) > 2
        assert abs(edge[0] - edge[-1]) < 1  # continuous across +-180 degrees
    assert not np.array_equal(*edges)


def test_a_season_keeps_the_shape_of_the_edge():
    base, _ = water_model(make("sphere", seed=4))
    longitude = np.tile(np.arange(-180.0, 180.0), 400)
    offset = np.repeat(np.arange(-10.0, 10.0, 0.05), 360)

    def cap(line, north):
        latitude = (line + offset) * (1 if north else -1)
        points = base.displacement.carrier(longitude, latitude)
        lines = (line, 0.0) if north else (0.0, line)
        return snow_at(base, longitude, latitude, points, *lines)

    for north in (True, False):
        for line in (56.5, 76.5):
            assert (cap(line, north) == cap(66.5, north)).mean() > 0.9999


def test_flat_worlds_have_no_snow():
    world = make("flat", seed=7)
    base, _ = water_model(world)
    points = np.array([(10.0, 10.0), (20.0, 4000.0)])
    assert not snow_at(base, *points.T, points).any()


def test_snow_and_climate_have_their_own_streams(tmp_path, monkeypatch):
    world = replace(make("sphere", seed=4), radius_m=200_000.0)  # gentle enough for no rock
    region = Region(-48, -40, 96, 80, 0.0, 61.8643)
    first = layers(world, region)
    assert (first["biome.png"] == SNOW).any() and not (first["biome.png"] == SNOW).all()
    monkeypatch.setattr(biomes, "SNOW_STREAM", "world.biomes.other")
    second = layers(world, region)
    assert not np.array_equal(first["biome.png"], second["biome.png"])
    for name in ("slope.png", "moisture.png"):
        assert np.array_equal(first[name], second[name])


def tundra_edge(base, north=True):
    """Latitude where tundra starts, at every degree of longitude."""
    longitude = np.arange(-180.0, 180.0)
    latitude = np.arange(40.0, 75.0, 0.05) * (1 if north else -1)
    first, second = (v.ravel() for v in np.meshgrid(longitude, latitude))
    cold = bands_at(base, second, base.displacement.carrier(first, second))[1]
    cold = cold.reshape(latitude.size, longitude.size)
    assert cold[-1].all() and not cold[0].any()
    return np.abs(latitude)[cold.argmax(axis=0)]


def band_offset(base, longitude, latitude):
    points = base.displacement.carrier(np.asarray(longitude), np.asarray(latitude))
    return biomes._edge_noise(base.world, biomes.BAND_STREAM, biomes.BAND_OFFSET_DEG, points)


def test_the_tundra_edge_is_irregular_and_within_the_bound():
    base, _ = water_model(make("sphere", seed=4))
    edges = [tundra_edge(base, north) for north in (True, False)]
    for edge in edges:
        assert (np.abs(edge - 56) <= 8.05).all()
        assert np.ptp(edge) > 2
        assert abs(edge[0] - edge[-1]) < 1
    assert not np.array_equal(*edges)


def test_the_band_offset_is_continuous_across_the_seam_and_the_poles():
    base, _ = water_model(make("sphere", seed=4))
    latitude = np.linspace(-89.0, 89.0, 90)
    west = band_offset(base, np.full(90, -180 + 1e-7), latitude)
    assert west == pytest.approx(band_offset(base, np.full(90, 180 - 1e-7), latitude), abs=1e-4)
    longitude = np.arange(-180.0, 180.0, 15)
    for pole in (90.0, -90.0):
        around = band_offset(base, longitude, np.full(24, pole - np.sign(pole) * 1e-7))
        assert np.ptp(around) < 1e-4
    everywhere = band_offset(base, *np.random.default_rng(1).uniform(-90, 90, (2, 20_000)))
    assert (np.abs(everywhere) <= 8).all() and np.ptp(everywhere) > 4


def test_flat_and_wrapped_worlds_have_no_tundra(monkeypatch):
    monkeypatch.setattr(biomes, "TUNDRA_DEG", -90.0)  # would cover any latitude
    for name in ("flat", "wrap join"):
        world, region = WORLDS[name]
        assert not (layers(world, region)["biome.png"] == TUNDRA).any()


def test_the_band_offset_has_its_own_stream(tmp_path, monkeypatch):
    world = replace(make("sphere", seed=4), radius_m=200_000.0)  # gentle enough for no rock
    base, _ = water_model(world)
    low, high = 40.0, 75.0  # bisect the tundra edge at longitude 0
    for _ in range(30):
        edge = (low + high) / 2
        at = np.array([edge])
        cold = bands_at(base, at, base.displacement.carrier(np.zeros(1), at))[1][0]
        low, high = (low, edge) if cold else (edge, high)
    region = Region(-48, -40, 96, 80, 0.0, edge)
    first = export(tmp_path / "first", world, region, biomes=True)
    again = export(tmp_path / "again", world, region, biomes=True)
    assert hashes(first) == hashes(again)
    ids = read_png(first / "biome.png")[0]
    assert (ids == TUNDRA).any() and not (ids == TUNDRA).all()
    monkeypatch.setattr(biomes, "BAND_STREAM", "world.biomes.other")
    other = export(tmp_path / "other", world, region, biomes=True)
    changed = {name for name, value in hashes(first).items() if hashes(other)[name] != value}
    assert {"biome.png", "moisture.png"} <= changed
    assert changed <= {
        "moisture.png",
        "biome.png",
        "biome-preview.png",
        "metadata.json",
        "README.md",
    }
    moved = read_png(other / "biome.png")[0] != ids
    assert not (ids[moved] == SNOW).any()


def test_snow_lies_over_tundra_in_every_season():
    world = replace(make("sphere", seed=4), overview_resolution=128)
    ids = {
        season: overview_arrays(world, season)[1]["biome.png"]
        for season in ("spring", "summer", "winter")
    }
    for season in ("summer", "winter"):
        changed = ids[season] != ids["spring"]
        assert ((ids[season][changed] == SNOW) | (ids["spring"][changed] == SNOW)).all()
    assert ((ids["spring"] == TUNDRA) & (ids["winter"] == SNOW)).any()
    melted = (ids["spring"] == SNOW) & (ids["summer"] != SNOW)
    assert set(ids["summer"][melted].tolist()) <= {TUNDRA, WETLAND, ROCK}
    assert (ids["summer"][melted] == TUNDRA).any()


def no_offset(monkeypatch):
    """The band value is the latitude itself."""
    monkeypatch.setattr(
        biomes, "_edge_noise", lambda w, s, b, points, f=None: np.zeros(len(points))
    )


def test_latitude_adds_the_tabled_moisture(monkeypatch):
    base, _ = water_model(make("sphere", seed=4))
    no_offset(monkeypatch)
    latitude = np.array([0.0, 10, 25, 40, 50, 65, 90, 17.5, -25])
    points = base.displacement.carrier(np.zeros(latitude.size), latitude)
    added = bands_at(base, latitude, points)[0]
    assert added == pytest.approx([0.22, 0.15, -0.2, 0, 0.08, 0, 0, -0.025, -0.2])
    zero = np.zeros(latitude.size)
    moisture = _moisture(zero + 0.5, zero, zero, zero, added)
    assert moisture[0] > 0.5 > moisture[2]


def test_savanna_ends_below_30_desert_below_45_and_tundra_starts_at_56_degrees(monkeypatch):
    base, _ = water_model(make("sphere", seed=4))
    no_offset(monkeypatch)
    latitude = np.array([-29.999, 30.0, 44.999, 45.0, -45.0, 55.999, 56.0])
    points = base.displacement.carrier(np.zeros(latitude.size), latitude)
    _, tundra, warm, hot = bands_at(base, latitude, points)
    assert np.flatnonzero(hot).tolist() == [0]
    assert np.flatnonzero(warm).tolist() == [0, 1, 2]
    assert np.flatnonzero(tundra).tolist() == [6]


def test_the_band_lines_read_every_octave():
    world = replace(make("sphere", seed=4), radius_m=6_371_000.0)  # nine octaves, four coarse
    moved = water_model(make("sphere", seed=4))[0].displacement  # directions have no radius
    base = SimpleNamespace(world=world, displacement=moved)
    rng = np.random.default_rng(2)
    longitude = rng.uniform(-180, 180, 40_000)
    for line, index in ((30.0, 3), (45.0, 2), (56.0, 1)):
        latitude = line + rng.uniform(-8, 8, 40_000)
        near = line - band_offset(base, longitude, np.full(40_000, line))  # about on the line
        latitude[::2] = near[::2] + rng.uniform(-0.05, 0.05, 20_000)
        t = latitude + band_offset(base, longitude, latitude)
        found = bands_at(base, latitude, base.displacement.carrier(longitude, latitude))
        reached = found[index] if index == 1 else ~found[index]
        assert np.array_equal(reached, t >= line)


def test_wrapped_and_flat_worlds_have_no_bands(monkeypatch):
    before = {name: layers(*WORLDS[name]) for name in ("flat", "wrap join")}
    monkeypatch.setattr(biomes, "BAND_MOISTURE", ((0, 90), (0.5, 0.5)))
    monkeypatch.setattr(biomes, "DESERT_MOISTURE", 2.0)
    monkeypatch.setattr(biomes, "DESERT_DEG", 200.0)
    monkeypatch.setattr(biomes, "SAVANNA_DEG", 200.0)
    monkeypatch.setattr(biomes, "TUNDRA_DEG", -90.0)
    for name, expected in before.items():
        found = layers(*WORLDS[name])
        for layer in expected:
            assert np.array_equal(found[layer], expected[layer]), (name, layer)


@pytest.mark.parametrize("kind, seed, found", [("flat", 3, STEPPE), ("sphere", 5, SAVANNA)])
def test_savanna_and_steppe_take_grassland_only(monkeypatch, kind, seed, found):
    world = make(kind, seed=seed)
    after = overview_arrays(world)[1]
    monkeypatch.setattr(biomes, "SAVANNA_DEG", -200.0)
    monkeypatch.setattr(biomes, "STEPPE_MOISTURE", -1.0)
    before = overview_arrays(world)[1]
    assert np.array_equal(before["moisture.png"], after["moisture.png"])
    moved = before["biome.png"] != after["biome.png"]
    assert set(before["biome.png"][moved].tolist()) == {GRASSLAND}
    assert set(after["biome.png"][moved].tolist()) == {found}


def test_bands_leave_the_wetland_width_alone(monkeypatch):
    world, region = WET["sphere"]
    seen = []

    def spy(*args):
        seen.append(wetland_shore(*args))
        return seen[-1]

    monkeypatch.setattr(biomes, "wetland_shore", spy)
    banded = layers(world, region)["moisture.png"]
    monkeypatch.setattr(biomes, "BAND_MOISTURE", ((0, 90), (0.0, 0.0)))
    plain = layers(world, region)["moisture.png"]
    assert not np.array_equal(banded, plain)
    half = len(seen) // 2  # one call per row batch
    first, second = np.concatenate(seen[:half]), np.concatenate(seen[half:])
    assert np.array_equal(first, second) and first.any()


def test_desert_regions_equal_their_tiles():
    world = make("sphere", seed=5)
    ids = overview_arrays(world)[1]["biome.png"]
    sand = [s for s in overview_samples(world) if ids[s[0], s[1]] == DESERT]
    assert sand
    centre = region_on(world, sand[len(sand) // 2][2])
    region = Region(-32, -24, 64, 48, centre.anchor_lon, centre.anchor_lat)
    whole = layers(world, region)
    assert (whole["biome.png"] == DESERT).any()
    for left in (32, 0):
        tile = layers(world, replace(region, x_m=region.x_m + left, width=32))
        for name in ("moisture.png", "biome.png"):
            assert np.array_equal(tile[name], whole[name][:, left : left + 32]), name


# Spacing 4004 / 52 = 77 m: an odd number, so every overview anchor is a region pixel centre.
ANCHORED = {
    "flat": (replace(make("flat", seed=7), overview_resolution=52), Region(2464, 1309, 462, 385)),
    "wrap": (replace(make("wrap", seed=4), overview_resolution=52), Region(2618, 2772, 385, 385)),
}


def overview_arrays(world, season="spring"):
    kept = {}
    pixels = generate_overview(world, kept=kept)
    symbols = np.zeros(pixels.shape, dtype=bool)
    return pixels, overview_layers(world, pixels, kept, symbols, season)


def assert_agrees_at_anchors(world, region):
    """Height, water, moisture and biome at every anchor inside `region`; returns the biomes."""
    pixels, overview = overview_arrays(world)
    step = 4004 // world.overview_resolution
    columns = np.arange(world.overview_resolution)
    x = columns[(columns * step + step // 2 >= region.x_m)]
    x = x[x * step + step // 2 < region.x_m + region.width]
    y = columns[(columns * step + step // 2 >= region.y_m)]
    y = y[y * step + step // 2 < region.y_m + region.height]
    at = np.ix_(y * step + step // 2 - region.y_m, x * step + step // 2 - region.x_m)
    found = layers(world, region)
    height = generate_region_water(world, region)[0]
    assert np.array_equal(height[at], pixels[np.ix_(y, x)])
    for name in ("moisture.png", "biome.png"):
        assert np.array_equal(found[name][at], overview[name][np.ix_(y, x)]), name
    return overview["biome.png"][np.ix_(y, x)]


@pytest.mark.parametrize("kind", ANCHORED)
def test_the_overview_agrees_with_a_region_at_its_anchors(kind):
    ids = assert_agrees_at_anchors(*ANCHORED[kind])
    assert {WATER, FOREST} <= set(ids.ravel().tolist())


def test_rock_agrees_at_anchors():
    world, region = ANCHORED["flat"]
    steep = replace(world, height_range_m=4 * world.height_range_m)
    assert ROCK in assert_agrees_at_anchors(steep, region)


def test_the_rock_step_leaves_slope_png_alone(monkeypatch):
    world, region = WORLDS["flat"]
    before = layers(world, region)
    monkeypatch.setattr(biomes, "ROCK_STEP_M", 1)
    after = layers(world, region)
    assert np.array_equal(before["slope.png"], after["slope.png"])
    assert np.array_equal(before["moisture.png"], after["moisture.png"])


@pytest.mark.parametrize("season", ["spring", "winter"])
def test_spherical_anchors_agree_with_one_pixel_regions(season):
    world = make("sphere", seed=5)  # its few overview samples hold desert and tundra
    pixels, overview = overview_arrays(world, season)
    seen = set()
    for row, column, position in overview_samples(world)[1::5]:
        region = region_on(world, position)
        found = layers(world, region, season)
        assert generate_region_water(world, region)[0][0, 0] == pixels[row, column]
        for name in ("moisture.png", "biome.png"):
            assert found[name][0, 0] == overview[name][row, column], name
        seen.add(int(overview["biome.png"][row, column]))
    assert len(seen) > 2
    for code in (DESERT, TUNDRA):
        some = [s for s in overview_samples(world) if overview["biome.png"][s[0], s[1]] == code]
        # winter snow covers this world's tundra
        assert some or (code, season) == (TUNDRA, "winter")
        for row, column, position in some[:: max(len(some) // 12, 1)]:
            found = layers(world, region_on(world, position), season)
            assert found["biome.png"][0, 0] == code, (row, column)
            assert found["moisture.png"][0, 0] == overview["moisture.png"][row, column]


@pytest.mark.parametrize("resolution, coarse", [(52, False), (26, True)])  # 77 m and 154 m
def test_the_preview_draws_symbols_and_is_calm_only_when_coarse(resolution, coarse):
    world = replace(make("wrap", seed=4), overview_resolution=resolution)
    kept = {}
    pixels = generate_overview(world, kept=kept)
    symbols = np.zeros(pixels.shape, dtype=bool)
    symbols[:, 5] = True
    found = overview_layers(world, pixels, kept, symbols)
    ids = found["biome.png"]
    calm = biomes._calm(ids, True)
    assert (calm != ids).any()
    ring = np.pad(np.pad(pixels, ((1, 1), (0, 0)), "edge"), ((0, 0), (1, 1)), "wrap")
    shown = np.where(symbols, WATER, calm if coarse else ids).astype(np.uint8)
    expected = biomes.biome_preview(shown, ring * (biomes._OVERVIEW_RELIEF / 65535))
    assert np.array_equal(found["biome-preview.png"], expected)


def test_the_coarse_preview_has_no_lone_pixels():
    ids = np.full((5, 6), GRASSLAND, dtype=np.uint8)
    ids[1, 1], ids[3, 4] = FOREST, WATER
    ids[1, 4] = WETLAND
    assert set(biomes._calm(ids, False).ravel().tolist()) == {GRASSLAND}
    wood = np.full((5, 6), FOREST, dtype=np.uint8)
    wood[2, 2], wood[1, 4] = WETLAND, GRASSLAND
    assert set(biomes._calm(wood, False).ravel().tolist()) == {FOREST}
    cold = np.full((7, 8), TUNDRA, dtype=np.uint8)
    cold[3, 3], cold[1, 5], cold[5, 1] = GRASSLAND, FOREST, WATER
    assert set(biomes._calm(cold, False).ravel().tolist()) == {TUNDRA}
    cold[cold == TUNDRA] = GRASSLAND
    cold[3, 3] = TUNDRA
    assert set(biomes._calm(cold, False).ravel().tolist()) == {GRASSLAND}
    sand = np.full((7, 8), DESERT, dtype=np.uint8)
    sand[3, 3], sand[1, 5], sand[5, 1] = GRASSLAND, FOREST, TUNDRA
    assert set(biomes._calm(sand, False).ravel().tolist()) == {DESERT}
    sand[sand == DESERT] = TUNDRA
    sand[3, 3] = DESERT
    assert set(biomes._calm(sand, False).ravel().tolist()) == {TUNDRA}
    for kind in (SAVANNA, STEPPE):
        sand[:] = kind
        sand[3, 3], sand[1, 5], sand[5, 1] = GRASSLAND, FOREST, DESERT
        assert set(biomes._calm(sand, False).ravel().tolist()) == {kind}
    lake = np.full((7, 8), SNOW, dtype=np.uint8)
    lake[3, 4:6] = WATER  # two samples of water stay; a lone one in snow does not
    lake[1, 1] = WATER
    assert np.flatnonzero(biomes._calm(lake, False) == WATER).tolist() == [28, 29]
    assert biomes._calm(lake, False)[1, 1] == SNOW
    joined = np.full((5, 6), GRASSLAND, dtype=np.uint8)
    joined[2, [0, -1]] = WATER  # neighbours across the join
    assert (biomes._calm(joined, True) == WATER).sum() == 2


BIOME_OVERVIEW = [
    "README.md",
    "biome-preview.png",
    "biome.png",
    "heightmap.png",
    "metadata.json",
    "moisture.png",
]


@pytest.mark.parametrize("kind", ["flat", "wrap", "sphere"])
def test_biome_overview_coexists_with_other_exports_in_either_order(tmp_path, kind):
    world = make(kind, seed=4)
    region = Region(0, 0, 8, 8, *((0.0, 0.0) if kind == "sphere" else ()))
    others = [
        lambda path: write_region(path, world, region, biomes=True),
        lambda path: write_overview(path, world, generate_overview(world)),
        lambda path: write_overview(path, world, generate_overview(world), water="major"),
    ]
    for name, order in (
        ("first", [*others, lambda path: write_biome_overview(path, world)]),
        ("second", [lambda path: write_biome_overview(path, world), *others]),
    ):
        path = tmp_path / name
        create_project(path, world)
        for publish in order:
            before = hashes(path)
            publish(path)
            after = hashes(path)
            assert all(after[k] == v for k, v in before.items() if k != "coverage.json")
    one = tmp_path / "first"
    assert hashes(one) == hashes(tmp_path / "second")

    directory = one / "overview-biomes-spring"
    assert sorted(p.name for p in directory.iterdir()) == BIOME_OVERVIEW
    record = {r.area_id: dict(r.artifacts) for r in load_project(one).coverage}
    assert sorted(record["overview-biomes-spring"]) == [
        f"overview-biomes-spring/{name}" for name in BIOME_OVERVIEW
    ]
    assert (directory / "heightmap.png").read_bytes() == (
        one / "overview/heightmap.png"
    ).read_bytes()
    meta = json.loads((directory / "metadata.json").read_bytes())
    assert "biomes" not in meta["omitted_layers"] and "slope" not in meta
    assert meta["biome"]["thresholds"]["rock_slope_step_metres"] == biomes.ROCK_STEP_M
    assert meta["moisture"]["dryness"]["weight"] == biomes.DRYNESS_WEIGHT
    for name in ("moisture.png", "biome.png"):
        image, depth, colour = read_png(directory / name)
        assert (depth, colour) == (8, 0) and image.shape == generate_overview(world).shape
    preview = read_png(directory / "biome-preview.png")[0]
    drawn = np.zeros(preview.shape[:2], dtype=np.uint8)
    draw_major_water(world, major_water(world), drawn)
    if kind == "flat":
        assert (drawn[read_png(directory / "biome.png")[0] != WATER] != 0).any()
    assert (preview[drawn != 0] == biomes.COLOURS[WATER]).all()
    assert_file_table(directory)

    before = hashes(tmp_path)
    with pytest.raises(FileExistsError):
        write_biome_overview(one, world)
    assert hashes(tmp_path) == before


def test_cli_rejects_biomes_with_major_water_or_without_hydrology(tmp_path, capsys):
    for name, world, options in (
        ("wet", make("flat"), ["--biomes", "--water", "major"]),
        ("dry", disabled(make("flat")), ["--biomes"]),
    ):
        path = tmp_path / name
        create_project(path, world)
        before = hashes(path)
        with pytest.raises(SystemExit) as error:
            main(["world-overview", "--project", str(path), *options])
        assert error.value.code == 2
        assert "biome" in capsys.readouterr().err.lower()
        assert hashes(path) == before
    assert main(["world-overview", "--project", str(tmp_path / "wet"), "--biomes"]) == 0
    assert "overview-biomes-spring" in capsys.readouterr().out


def plain(world, sea_columns=(0,), ridge=None):
    """A backbone of flat ground 20 m above the sea, with the sea in whole columns."""
    base, _ = water_model(world)
    columns = base.mesh.layout.columns
    column = np.arange(len(base.mesh.cell_ids)) % columns
    sea = np.isin(column, sea_columns)
    ground = np.where(sea, 0.0, 100.0)
    if ridge is not None:
        ground[column == ridge] = 300.0
    return replace(base, drainage=replace(base.drainage, sea=sea, ground_m=ground))


def continent(width_m=4_000_000.0):
    world = replace(
        make("flat", seed=7),
        width_m=width_m,
        height_m=width_m,
        hydrology=replace(make("flat").hydrology, backbone_resolution=16),
    )
    return world


def test_dryness_grows_with_the_way_from_the_sea():
    dry = biomes.dryness_cells(plain(continent())).reshape(16, 16)
    assert (dry[:, 0] == 0).all() and (np.diff(dry, axis=1) >= 0).all()  # capped at 1
    assert (np.diff(dry[:, :8], axis=1) > 0).all()
    assert np.array_equal(dry, biomes.dryness_cells(plain(continent())).reshape(16, 16))


def test_land_behind_a_ridge_is_drier_than_as_far_from_the_sea_without_one():
    dry = biomes.dryness_cells(plain(continent(), (0, 15), ridge=3)).reshape(16, 16)
    assert (dry[:, 4:7] > dry[:, 11:8:-1] + 0.2).all()


def test_only_climbing_costs_and_the_way_may_be_diagonal(monkeypatch):
    monkeypatch.setattr(biomes, "DRY_FULL_M", 1e9)  # nothing reaches the cap
    base = plain(continent(), ridge=3)
    dry = biomes.dryness_cells(base).reshape(16, 16)
    step = dry[8, 2] - dry[8, 1]
    assert dry[8, 4] - dry[8, 3] == pytest.approx(step)  # down again: the distance alone
    one = np.arange(256) == 0
    corner = biomes.dryness_cells(replace(base, drainage=replace(base.drainage, sea=one)))
    assert corner[17] == pytest.approx(dry[8, 1] + (np.sqrt(2) - 1) * step)


def test_the_way_from_the_sea_crosses_the_wrap_join():
    world = replace(continent(), boundary="wrap_x")
    dry = biomes.dryness_cells(plain(world)).reshape(16, 16)
    assert dry[:, 15] == pytest.approx(dry[:, 1])


def test_dryness_moves_moisture_but_keeps_the_average_of_the_land(harsh, monkeypatch):
    monkeypatch.setattr(biomes, "DRY_FULL_M", 1e7)  # nothing reaches the cap
    base, _ = water_model(make("sphere", seed=4))
    land = ~base.drainage.sea
    dry = biomes.dryness_cells(base)[land]
    mean = np.average(dry, weights=base.mesh.areas_m2[land])
    assert biomes._dryness(base.world)[1] == pytest.approx(mean) and mean != pytest.approx(
        dry.mean()
    )
    taken = biomes._drying(base, base.mesh.positions[land])
    assert taken.min() < 0 < taken.max()


def test_a_world_without_sea_is_not_dry_and_a_small_one_hardly():
    assert not biomes.dryness_cells(plain(continent(), ())).any()
    small = biomes.dryness_cells(plain(continent(16_000.0), ridge=3))
    assert 0 < small.max() <= 16 / 4000


@pytest.fixture
def harsh(monkeypatch):
    """Make the 4 km test worlds as dry as continents."""
    monkeypatch.setattr(biomes, "DRY_WORLD_M", 1000.0)
    monkeypatch.setattr(biomes, "DRY_FULL_M", 3000.0)
    biomes._dryness.cache_clear()
    yield
    biomes._dryness.cache_clear()


@pytest.mark.parametrize("kind", ANCHORED)
def test_dry_regions_agree_with_the_overview_at_anchors(harsh, kind):
    world, region = ANCHORED[kind]
    base, _ = water_model(world)
    x, y = np.meshgrid(np.linspace(1, 4000, 50), np.linspace(1, 4000, 50))
    dry = biomes.dryness_at(base, base.displacement.carrier(x, y))
    assert dry.max() - dry.min() > 0.3
    assert_agrees_at_anchors(world, region)


def test_dryness_joins_the_wrap_and_does_not_depend_on_order(harsh):
    base, _ = water_model(make("wrap", seed=4))
    y = np.linspace(1, 4000, 200)
    east = np.stack((np.full(200, 4004 - 1e-7), y), axis=1)
    west = np.stack((np.full(200, 1e-7), y), axis=1)
    values = biomes.dryness_at(base, east)
    assert values.max() > 0.3
    assert values == pytest.approx(biomes.dryness_at(base, west), abs=1e-6)
    assert np.array_equal(values[::-1], biomes.dryness_at(base, east[::-1]))


def test_dryness_joins_the_cube_edges_and_the_poles(harsh):
    base, _ = water_model(make("sphere", seed=4))
    rng = np.random.default_rng(1)
    points = rng.normal(size=(4000, 3))
    # Onto the twelve cube edges: two coordinates of equal size.
    points[:, 1] = np.sign(points[:, 1]) * np.abs(points[:, 0])
    points[:, 2] *= np.abs(points[:, 0]) / np.abs(points[:, 2]).max()
    points = np.concatenate((points, points[:, (2, 0, 1)], points[:, (1, 2, 0)]))
    points /= np.linalg.norm(points, axis=1)[:, None]
    values = biomes.dryness_at(base, points)
    assert values.max() > 0.3
    step = rng.normal(size=points.shape) * 1e-9
    assert values == pytest.approx(biomes.dryness_at(base, points + step), abs=1e-6)
    for pole in (1, -1):
        near = np.array([(a * 1e-9, b * 1e-9, pole) for a in (1, -1) for b in (1, -1)])
        assert np.ptp(biomes.dryness_at(base, near)) < 1e-6


# A sphere gentle enough for no rock, with overview samples on both sides of both snow lines.
SEASONAL = replace(make("sphere", seed=4), radius_m=200_000.0, overview_resolution=48)
BOTH_CAPS = replace(SEASONAL, seed=2)  # with land under both snow lines
SNOWY = Region(-48, -40, 96, 80, -180.0, 61.0)  # snow in northern winter only


def test_a_flat_world_overview_has_no_summer(tmp_path):
    create_project(tmp_path / "world", make("flat"))
    with pytest.raises(ValueError, match="latitude"):
        write_biome_overview(tmp_path / "world", make("flat"), "summer")


def test_snow_lines_of_the_seasons():
    assert [biomes.snow_lines(s) for s in ("spring", "summer", "autumn", "winter")] == [
        (66.5, 66.5),
        (76.5, 56.5),
        (66.5, 66.5),
        (56.5, 76.5),
    ]


def test_seasons_of_the_overview_move_snow_only_and_coexist_in_any_order(tmp_path):
    seasons = ("spring", "summer", "autumn", "winter")
    for name, order in (("first", seasons), ("second", seasons[::-1])):
        create_project(tmp_path / name, BOTH_CAPS)
        for season in order:
            before = hashes(tmp_path / name)
            write_biome_overview(tmp_path / name, BOTH_CAPS, season)
            after = hashes(tmp_path / name)
            assert all(after[k] == v for k, v in before.items() if k != "coverage.json")
    assert hashes(tmp_path / "first") == hashes(tmp_path / "second")

    found = {}
    for season in seasons:
        directory = tmp_path / "first" / f"overview-biomes-{season}"
        files = {n: read_png(directory / n)[0] for n in ("heightmap.png", "moisture.png")}
        found[season] = files | {"biome": read_png(directory / "biome.png")[0]}
        meta = json.loads((directory / "metadata.json").read_bytes())
        guide = assert_file_table(directory)
        north, south = biomes.snow_lines(season)
        assert meta["biome"]["snow"]["north_line_degrees"] == north
        assert meta["biome"]["snow"]["south_line_degrees"] == south
        assert meta["season"] == season and f"Season: {season}" in guide
        assert f"near {north} degrees north and {south} south" in guide.replace("\n", " ")
    spring = found["spring"]
    rows = spring["biome"].shape[0]
    north, south = slice(0, rows // 2), slice(rows // 2, rows)
    counts = {
        s: [int((v["biome"][half] == SNOW).sum()) for half in (north, south)]
        for s, v in found.items()
    }
    assert counts["summer"][0] < counts["spring"][0] < counts["winter"][0]
    assert counts["winter"][1] < counts["spring"][1] < counts["summer"][1]
    for season, layer in found.items():
        for name in ("heightmap.png", "moisture.png"):
            assert np.array_equal(layer[name], spring[name]), (season, name)
        changed = layer["biome"] != spring["biome"]
        assert ((layer["biome"] == SNOW) | (spring["biome"] == SNOW))[changed].all()
    assert np.array_equal(found["autumn"]["biome"], spring["biome"])


def test_seasons_of_a_region_move_snow_only_and_spring_is_the_default(tmp_path):
    path = tmp_path / "world"
    create_project(path, SEASONAL)
    default = write_region(path, SEASONAL, SNOWY, biomes=True)
    made = {
        s: write_region(path, SEASONAL, SNOWY, biomes=True, season=s)
        for s in ("summer", "autumn", "winter")
    }
    with pytest.raises(FileExistsError):  # spring keeps the area of a request without a season
        write_region(path, SEASONAL, SNOWY, biomes=True, season="spring")
    assert len({default, *made.values()}) == 4
    assert json.loads((default / "metadata.json").read_bytes())["season"] == "spring"
    same = ("heightmap.png", "heightmap.r16", "water.png", "water.json", "water-preview.png")
    for season, directory in made.items():
        for name in (*same, "slope.png", "moisture.png"):
            assert (directory / name).read_bytes() == (default / name).read_bytes(), (season, name)
        assert json.loads((directory / "metadata.json").read_bytes())["season"] == season
        assert f"Season: {season}" in (directory / "README.md").read_text()
    for name in ("biome.png", "biome-preview.png"):
        assert (made["autumn"] / name).read_bytes() == (default / name).read_bytes()
    snow = {s: int((read_png(d / "biome.png")[0] == SNOW).sum()) for s, d in made.items()}
    assert snow["winter"] > snow["summer"] == 0


@pytest.mark.parametrize(
    "kind, options, message",
    [
        ("flat", ["--biomes", "--season", "summer"], "latitude"),
        ("flat", ["--biomes", "--season", "autumn"], "latitude"),
        ("sphere", ["--season", "winter"], "--biomes"),
        ("sphere", ["--biomes", "--season", "summr"], "unknown season"),
    ],
)
@pytest.mark.parametrize("command", ["world-overview", "region-export"])
def test_cli_rejects_a_season_before_any_write(tmp_path, capsys, command, kind, options, message):
    path = tmp_path / "world"
    create_project(path, make(kind))
    before = sorted(tmp_path.rglob("*")), hashes(tmp_path)
    grid = [] if command == "world-overview" else ["--x", "0", "--y", "0"]
    if grid and kind == "sphere":
        grid += ["--anchor-lon", "0", "--anchor-lat", "0"]
    with pytest.raises(SystemExit) as error:
        main([command, "--project", str(path), *grid, *options])
    assert error.value.code == 2 and message in capsys.readouterr().err
    assert (sorted(tmp_path.rglob("*")), hashes(tmp_path)) == before


def test_cli_publishes_a_season(tmp_path, capsys):
    path = tmp_path / "world"
    create_project(path, make("sphere"))
    command = ["world-overview", "--project", str(path), "--biomes", "--season", "winter"]
    assert main(command) == 0
    assert "overview-biomes-winter" in capsys.readouterr().out
    command = ["region-export", "--project", str(path), "--x", "0", "--y", "0", "--width", "16"]
    command += ["--height", "16", "--anchor-lon", "0", "--anchor-lat", "0", "--biomes"]
    assert main([*command, "--season", "winter"]) == 0
    directory = json.loads(capsys.readouterr().out)["directory"]
    assert json.loads(Path(directory, "metadata.json").read_bytes())["season"] == "winter"
    assert "overview-biomes-<season>/" in (path / "README.md").read_text()
