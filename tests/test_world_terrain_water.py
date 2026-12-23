"""Hydrology-enabled worlds: conditioned overview and region terrain, continuous everywhere."""

import hashlib
import math
from dataclasses import replace
from functools import cache

import numpy as np
import pytest

from pixel_world import conditioning, regional
from pixel_world import water_refinement as fine
from pixel_world.conditioning import WaterConditioner, water_model
from pixel_world.coordinates import FACES
from pixel_world.displacement import Displacement
from pixel_world.overview import (
    generate_overview,
    overview_metadata,
    overview_shape,
    overview_to_world,
)
from pixel_world.regional import Region, generate_region
from pixel_world.world import LIMITS, HydrologyDefinition, WorldDefinition
from pixel_world.writer import create_project, load_project, write_overview, write_region

# A small river threshold so that finer water, not only the backbone, is materialized;
# a coarse finest span keeps the whole-world reference queries cheap.
SETTINGS = HydrologyDefinition(
    model="hierarchical-v1",
    backbone_resolution=4,
    min_river_area_m2=20_000,
    finest_cell_span_m=128,
)
SEAM, CORNER, NORTH, SOUTH = (45.0, 0.0), (45.0, 35.26438968), (0.0, 90.0), (0.0, -90.0)
SEED = 4  # a flat and wrapped world with an inland backbone river


def make(kind, *, erosion=0, seed=42, settings=SETTINGS):
    """Overview spacing is an odd 1001 m on flat worlds, so anchors are regional pixel centres."""
    dimensions = (
        {"geometry": "sphere", "radius_m": 1000.0}
        if kind == "sphere"
        else {
            "geometry": "flat",
            "width_m": 4004.0,
            "height_m": 4004.0,
            "boundary": "wrap_x" if kind == "wrap" else "bounded",
        }
    )
    return WorldDefinition(
        seed=seed,
        geography="world",
        overview_resolution=4,
        parameters=(("erosion_iterations", erosion),),
        hydrology=settings,
        **dimensions,
    )


def disabled(world):
    return replace(world, hydrology=HydrologyDefinition())


def positions(world, region):
    x = region.x_m + np.arange(region.width) + 0.5
    y = region.y_m + np.arange(region.height) + 0.5
    return regional._positions(world, region, x[None, :], y[:, None])


def whole_world(world, base):
    """Every backbone cell: the reference that does not depend on any window arithmetic."""
    columns, rows = base.mesh.layout.columns, base.mesh.layout.rows
    faces = sorted(FACES) if world.geometry == "sphere" else ("flat",)
    return tuple(fine.WaterWindow(face, 0.0, 0.0, float(columns), float(rows)) for face in faces)


@cache
def all_water(world):
    """The whole-world reference conditioner; expensive, so shared between tests."""
    base, cells = water_model(world)
    return WaterConditioner(base, fine.query_water(base, whole_world(world, base)), cells)


def river_point(world):
    """A point on a backbone river, away from the map edges."""
    base, _ = water_model(world)
    for feature in base.features:
        if feature.kind == "river":
            a, b = np.asarray(feature.geometry[:2])
            # The geometry is on the carrier; the river runs through its real position.
            x, y = Displacement(base).real(((a + b) / 2)[None])[0]
            if 300 < x < 3700 and 300 < y < 3700:
                return int(x), int(y)
    raise AssertionError("fixture has no inland river")


def assert_submerged(world, region, pixels, conditioner):
    """Every wet pixel of the final raster is at least one uint16 step below its surface."""
    category, surface = conditioner.sample(*positions(world, region))
    wet = category > 0
    step = world.height_range_m / 65535
    assert np.all(world.height_min_m + pixels[wet] * step <= surface[wet] - step + 1e-9)
    return category


def tiles(world, region):
    half_w, half_h = region.width // 2, region.height // 2
    rows = [
        [
            generate_region(
                world,
                replace(
                    region,
                    x_m=region.x_m + dx,
                    y_m=region.y_m + dy,
                    width=region.width - half_w if dx else half_w,
                    height=region.height - half_h if dy else half_h,
                ),
            )
            for dx in (0, half_w)
        ]
        for dy in (0, half_h)
    ]
    return np.block(rows)


def overlapping(world, region, whole):
    for dx, dy, width, height in ((0, 0, 170, 130), (90, 40, 101, 160), (131, 99, 1, 1)):
        crop = replace(region, x_m=region.x_m + dx, y_m=region.y_m + dy, width=width, height=height)
        assert np.array_equal(
            generate_region(world, crop), whole[dy : dy + height, dx : dx + width]
        )


def overview_samples(world):
    rows, columns = overview_shape(world)
    return [
        (row, column, overview_to_world(world, column + 0.5, row + 0.5))
        for row in range(rows)
        for column in range(columns)
    ]


def region_on(world, position):
    """A one-pixel region whose centre is exactly the given world position."""
    if world.geometry == "flat":
        return Region(int(position[0] - 0.5), int(position[1] - 0.5), 1, 1)
    lon, lat = position
    for _ in range(50):
        region = Region(0, 0, 1, 1, lon, lat)
        x, y = positions(world, region)
        lon += (position[0] - float(x[0, 0]) + 180) % 360 - 180
        lat += position[1] - float(y[0, 0])
    return Region(0, 0, 1, 1, lon, lat)


@pytest.mark.parametrize(
    "kind,erosion",
    [("flat", 0), ("flat", 2), ("wrap", 2), ("sphere", 2)],
    ids=["flat-raw", "flat", "wrap", "sphere"],
)
def test_regions_reproduce_every_conditioned_overview_anchor(kind, erosion):
    world = make(kind, erosion=erosion)
    overview = generate_overview(world)
    conditioner, crossed = all_water(world), 0
    samples = overview_samples(world)
    # A sphere query costs seconds, so take every third of its 32 anchors, on all four rows.
    for row, column, position in samples[::3] if kind == "sphere" else samples:
        region = region_on(world, position)
        x, y = positions(world, region)
        assert conditioning.anchor_distance_m(world, x, y)[0, 0] < 1e-6
        assert generate_region(world, region)[0, 0] == overview[row, column]
        crossed += bool(conditioner.sample(x, y)[0][0, 0])
    # Inherited rivers start at backbone centres, which here are overview anchors.
    assert crossed
    assert np.any(overview != generate_overview(disabled(world)))


@pytest.mark.parametrize(
    "kind,erosion", [("flat", 0), ("flat", 2), ("wrap", 2)], ids=["flat-raw", "flat", "wrap"]
)
def test_flat_partitions_are_bit_identical_with_water_across_the_cuts(kind, erosion):
    world = make(kind, erosion=erosion, seed=SEED)
    x, y = river_point(world)
    region = Region(x - 128, y - 128, 256, 256)
    whole = generate_region(world, region)
    assert np.array_equal(tiles(world, region), whole)
    overlapping(world, region, whole)
    category = assert_submerged(world, region, whole, all_water(world))
    assert category[:, 127:129].any() or category[127:129].any()
    assert np.any(whole != generate_region(disabled(world), region))


@pytest.mark.parametrize(
    "anchor,erosion,seed",
    [(SEAM, 2, 42), (CORNER, 2, 42), (NORTH, 2, 42), (SOUTH, 0, 43)],
    ids=["seam-eroded", "corner-eroded", "north-eroded", "south"],
)
def test_spherical_partitions_cross_seams_corners_and_poles(anchor, erosion, seed):
    world = make("sphere", erosion=erosion, seed=seed)
    region = Region(-128, -128, 256, 256, *anchor)
    whole = generate_region(world, region)
    assert np.array_equal(tiles(world, region), whole)
    overlapping(world, region, whole)
    category = assert_submerged(world, region, whole, all_water(world))
    assert category.any()


@pytest.mark.parametrize(
    "kind,region",
    [
        ("flat", Region(0, 0, 300, 200)),
        ("flat", Region(3704, 3804, 300, 200)),
        ("wrap", Region(-150, 1800, 300, 200)),
        ("sphere", Region(-150, -100, 300, 200, *CORNER)),
        ("sphere", Region(-60, 90, 120, 100, *NORTH)),
    ],
    ids=["north-west", "south-east", "join", "corner", "off-centre"],
)
def test_requested_windows_see_the_same_water_as_the_whole_world(kind, region, monkeypatch):
    world = make(kind)
    result = generate_region(world, region)
    monkeypatch.setattr(regional, "water_windows", lambda world, base, *_: whole_world(world, base))
    assert np.array_equal(generate_region(world, region), result)


def test_wrap_join_is_one_continuous_terrain():
    world = make("wrap", erosion=2)
    seam = generate_region(world, Region(-150, 1800, 300, 200))
    assert np.array_equal(generate_region(world, Region(3854, 1800, 300, 200)), seam)
    west = generate_region(world, Region(3854, 1800, 150, 200))
    east = generate_region(world, Region(0, 1800, 150, 200))
    assert np.array_equal(np.hstack((west, east)), seam)
    turn = Region(-150, 1800, 4004, 8)  # a full circumference meets itself
    assert np.array_equal(
        generate_region(world, turn)[:, :300],
        generate_region(world, Region(-150, 1800, 300, 8)),
    )


@pytest.mark.parametrize("kind", ["flat", "sphere"])
def test_terrain_outside_water_influence_is_the_unconditioned_terrain(kind, monkeypatch):
    world = make(kind, seed=SEED, settings=replace(SETTINGS, min_river_area_m2=400_000))
    anchor = () if kind == "flat" else SEAM
    region = (
        Region(1500, 2800, 700, 700) if kind == "flat" else Region(-128, -128, 256, 256, *anchor)
    )
    first, second = positions(world, region)
    untouched = all_water(world).apply(first, second, np.ones(first.shape)) == 1
    enabled = generate_region(world, region)
    monkeypatch.setattr(regional, "_condition_water", lambda *_: None)
    raw = generate_region(world, region)
    assert untouched.any() and (enabled != raw).any()
    assert np.array_equal(enabled[untouched], raw[untouched])


def test_river_reaching_the_bounded_map_edge_is_wet_up_to_the_edge():
    world = make("flat")
    base, _ = water_model(world)
    outlets = [f for f in base.features if f.kind == "world-outlet" and f.width_m > 0]
    assert outlets
    conditioner = all_water(world)
    for outlet in outlets:
        start, end = np.asarray(outlet.geometry)
        assert min(*end, *(4004 - end)) == 0
        t = np.linspace(0, 1, 2001)[:, None]
        moved = Displacement(base)
        x, y = moved.positions(moved.real(start + t * (end - start)))
        assert np.all(conditioner.sample(x, y)[0] > 0)
        edge = np.clip(np.array((x[-1], y[-1])).astype(int), 0, 4003)
        region = Region(int(edge[0]), int(edge[1]), 1, 1)
        category = assert_submerged(world, region, generate_region(world, region), conditioner)
        assert category[0, 0] > 0


def test_small_world_with_default_settings_exports_conditioned_terrain():
    """Banks of 128 m span most of a 500 m world: the densest geometry the defaults can produce."""
    world = WorldDefinition(
        seed=42,
        geometry="flat",
        geography="world",
        width_m=500.0,
        height_m=500.0,
        overview_resolution=64,
        hydrology=HydrologyDefinition(model="hierarchical-v1"),
    )
    region = Region(122, 122, 256, 256)
    whole = generate_region(world, region)
    assert np.array_equal(tiles(world, region), whole)
    assert assert_submerged(world, region, whole, all_water(world)).any()
    assert np.any(whole != generate_region(disabled(world), region))
    assert np.any(generate_overview(world) != generate_overview(disabled(world)))


def digests(root):
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.mark.parametrize("kind", ["flat", "sphere"])
def test_export_order_reopening_and_cache_removal_do_not_change_files(tmp_path, kind):
    world = make(kind, erosion=1)
    region = Region(900, 900, 128, 128) if kind == "flat" else Region(-64, -64, 128, 128, *CORNER)
    results = []
    for name, overview_first in (("a", True), ("b", False)):
        water_model.cache_clear()
        out = tmp_path / name
        create_project(out, world)
        steps = [
            lambda out=out: write_overview(out, world, generate_overview(world)),
            lambda out=out: write_region(out, world, region),
        ]
        for step in steps if overview_first else steps[::-1]:
            water_model.cache_clear()
            assert load_project(out).definition == world
            step()
        files = digests(out)
        files.pop("coverage.json")  # ordered by completion; its records are compared instead
        records = sorted(load_project(out).coverage, key=lambda r: r.area_id)
        results.append((files, records))
    assert results[0] == results[1]
    assert len(results[0][0]) > 6


def test_water_model_cache_is_bounded_and_does_not_affect_results():
    first, second = make("flat"), make("flat", seed=43)
    region = Region(900, 900, 64, 64)
    before = generate_region(first, region)
    generate_region(second, region)
    assert water_model.cache_info().maxsize == 1
    assert water_model.cache_info().currsize == 1
    assert np.array_equal(generate_region(first, region), before)


@pytest.mark.parametrize("anchor", [SEAM, CORNER, NORTH, SOUTH], ids=["seam", "corner", "n", "s"])
def test_spherical_windows_hold_every_pixel_on_its_own_face(anchor):
    """Direct check: on small test spheres the query context alone would hide a missing window."""
    world = replace(make("sphere"), radius_m=100_000.0)
    base, _ = water_model(world)
    region = Region(-512, -512, 1024, 1024, *anchor)
    windows = regional.water_windows(world, base, region)
    assert len(windows) <= LIMITS["refinement_windows"]
    first, second = np.broadcast_arrays(*positions(world, region))
    points = Displacement(base).carrier(first, second).reshape(*first.shape, 3)
    covered = np.zeros(first.shape, dtype=bool)
    for window in windows:
        normal, right, down = np.asarray(FACES[window.face], dtype=float)
        facing = points @ normal
        front = facing > 0.5
        u, v = ((1 + points @ axis / np.where(front, facing, 1)) * 2 for axis in (right, down))
        covered |= (
            front
            & (u >= window.x_min)
            & (u <= window.x_max)
            & (v >= window.y_min)
            & (v <= window.y_max)
        )
    assert covered.all()
    # The boxes stay local: a kilometre of pixels never asks for more than a sliver of a face.
    assert all(w.x_max - w.x_min < 0.1 and w.y_max - w.y_min < 0.1 for w in windows)


@pytest.mark.usefixtures("undisplaced")
def test_refinement_suitability_field_stays_raw(monkeypatch):
    world = make("flat", seed=8)  # its first inland river cuts into the raw ground
    x, y = river_point(world)
    region = Region(x - 64, y - 64, 128, 128)
    raw = regional.terrain_samples(world, *positions(world, region))
    assert np.any(generate_region(world, region) != raw)
    monkeypatch.setattr(regional, "_condition_water", lambda *_: None)
    assert np.array_equal(generate_region(world, region), raw)


def test_disabled_worlds_do_no_hydrology_work(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("hydrology work for a disabled world")

    for module in (regional, conditioning):
        monkeypatch.setattr(module, "water_model", forbidden)
        monkeypatch.setattr(module, "WaterConditioner", forbidden)
    monkeypatch.setattr(regional, "query_water", forbidden)
    world = disabled(make("flat"))
    generate_overview(world)
    generate_region(world, Region(0, 0, 16, 16))
    assert regional.region_metadata(world, Region(0, 0, 16, 16))["water"] == {
        "status": "omitted",
        "coverage": None,
        "resolution_m": None,
        "exact_global_drainage": False,
    }


@pytest.mark.parametrize("kind", ["flat", "sphere"])
def test_metadata_records_the_model_and_its_limits(kind):
    world = make(kind)
    region = Region(0, 0, 8, 8) if kind == "flat" else Region(0, 0, 8, 8, *SEAM)
    coarse = overview_metadata(world, generate_overview(world))
    detail = regional.region_metadata(world, region)
    backbone_span = 1001.0 if kind == "flat" else 500.0
    finest_span = backbone_span / (16 if kind == "flat" else 4)
    for meta, span in ((coarse, backbone_span), (detail, finest_span)):
        block = meta["water"]
        assert "water" in meta["omitted_layers"]
        assert block["status"] == "omitted from this export"
        assert block["model"] == "hierarchical-v1"
        assert block["model_id"] == SETTINGS.model_id(world)
        assert block["parameters"] == SETTINGS.to_dict()
        assert block["exact_global_drainage"] is False
        assert "model-estimated" in block["drainage"]
        assert block["resolution_m"] == span
        assert str(span) in block["unresolved_detail"]
    assert coarse["water"]["terrain_conditioning"].startswith("backbone only")
    assert "finest" in detail["water"]["terrain_conditioning"]


@pytest.mark.parametrize("limit", ["refinement_patches", "geometry_vertices"])
def test_budget_failure_leaves_the_project_byte_identical(tmp_path, monkeypatch, limit):
    world = make("flat")
    out = tmp_path / "world"
    create_project(out, world)
    write_region(out, world, Region(900, 900, 32, 32))
    before = digests(out), sorted(str(p) for p in out.rglob("*"))
    monkeypatch.setattr(fine, "LIMITS", LIMITS | {limit: 0})
    water_model.cache_clear()
    with pytest.raises(ValueError, match="budget"):
        write_region(out, world, Region(100, 100, 32, 32))
    assert (digests(out), sorted(str(p) for p in out.rglob("*"))) == before


def test_creation_builds_the_actual_model_before_any_write(tmp_path, monkeypatch):
    monkeypatch.setattr(fine, "LIMITS", LIMITS | {"geometry_vertices": 0})
    water_model.cache_clear()
    with pytest.raises(ValueError, match="budget"):
        create_project(tmp_path / "parent" / "world", make("flat"))
    assert not (tmp_path / "parent").exists()
    assert math.isfinite(generate_overview(disabled(make("flat"))).mean())
