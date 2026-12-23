"""Enabled worlds: own coarse relief, several oceans and rivers selected relative to the world."""

import hashlib
from dataclasses import replace

import numpy as np
import pytest

from pixel_world import world_overview_water as wow
from pixel_world import world_water as water
from pixel_world.conditioning import water_model
from pixel_world.displacement import Displacement
from pixel_world.overview import generate_overview, geography_field, overview_metadata
from pixel_world.regional import Region, generate_region
from pixel_world.seeds import step_rng
from pixel_world.world import HydrologyDefinition, WorldDefinition
from pixel_world.world_overview_water import (
    major_water,
    overview_water_document,
    overview_water_raster,
    river_thresholds,
)

ENABLED = HydrologyDefinition(model="hierarchical-v1")
SIZES = {
    "flat": {"geometry": "flat", "width_m": 4000.0, "height_m": 3000.0},
    "wrap": {"geometry": "flat", "width_m": 4000.0, "height_m": 3000.0, "boundary": "wrap_x"},
    "sphere": {"geometry": "sphere", "radius_m": 2000.0},
}
GEOGRAPHIES = ("region", "island", "peninsula", "continent", "world")
# Overview and 64 m region of seed 42. The overviews are those of generator 0.8.0, before the relief
# existed; the regions changed once since, when the pattern at their overview anchors was removed.
DISABLED_HASHES = {
    "flat": "590b0a9a73ec6484 e8efaaea193e963f 1014ed3bd0a18bc3 597f46aef9c8507b",
    "wrap": "590b0a9a73ec6484 e8efaaea193e963f 471215ab95c9860c 43509634e24077cb",
    "sphere": "7be0c4aa493486c3 8852814a30e4f24f 7f4821d039cc0436 89e4656c8f155cdb",
}


def field(world, first, second):
    return geography_field(world, first, second, step_rng(world.seed, "world.geography"))


@pytest.mark.parametrize("kind", SIZES)
@pytest.mark.parametrize("geography", GEOGRAPHIES)
def test_disabled_worlds_keep_their_recorded_terrain(kind, geography):
    world = WorldDefinition(seed=42, geography=geography, overview_resolution=64, **SIZES[kind])
    digest = hashlib.sha256(generate_overview(world).astype("<u2").tobytes())
    sphere = kind == "sphere"
    anchor = (20.0, 10.0) if sphere else ()
    corner = (-32, -32) if sphere else (1900, 1400)
    region = generate_region(world, Region(*corner, 64, 64, *anchor))
    digest.update(region.astype("<u2").tobytes())
    # "world" shares the hash of "region": both are the open field.
    expected = DISABLED_HASHES[kind].split()[GEOGRAPHIES.index(geography) % 4]
    assert digest.hexdigest()[:16] == expected


@pytest.mark.parametrize("kind", SIZES)
@pytest.mark.parametrize("geography", GEOGRAPHIES)
def test_enabled_worlds_have_their_own_recorded_field(kind, geography):
    plain = WorldDefinition(seed=42, geography=geography, overview_resolution=16, **SIZES[kind])
    world = replace(plain, hydrology=ENABLED)
    x = np.linspace(-170, 170, 40) if kind == "sphere" else np.linspace(1, 3999, 40)
    y = np.linspace(-80, 80, 40) if kind == "sphere" else np.linspace(1, 2999, 40)
    assert not np.array_equal(field(world, x, y), field(plain, x, y))
    assert not np.array_equal(field(world, x, y), field(replace(world, seed=43), x, y))
    recorded = overview_metadata(world, generate_overview(plain))["sampling"]
    assert recorded["field"] != "six-wave-world-geography-v1"
    assert "world.water.backbone" in recorded["step"]


@pytest.mark.parametrize("geography", ["world", "continent"])
def test_relief_is_continuous_across_the_join_the_seam_and_the_poles(geography):
    y = np.linspace(1, 2999, 100)
    wrap = WorldDefinition(seed=42, geography=geography, hydrology=ENABLED, **SIZES["wrap"])
    np.testing.assert_allclose(field(wrap, 0.0, y), field(wrap, 4000.0, y), atol=1e-12)
    np.testing.assert_allclose(field(wrap, -1e-6, y), field(wrap, 0.0, y), atol=1e-6)
    globe = WorldDefinition(seed=42, geography=geography, hydrology=ENABLED, **SIZES["sphere"])
    latitude = np.linspace(-90, 90, 181)
    np.testing.assert_allclose(
        field(globe, -180.0, latitude), field(globe, 180.0, latitude), atol=1e-12
    )
    for pole in (-90.0, 90.0):
        values = field(globe, np.linspace(-180, 180, 73), pole)
        np.testing.assert_allclose(values, values[0], atol=1e-12)


def test_relief_constants_are_saved_and_validated_on_load():
    saved = ENABLED.to_dict()
    assert saved["relief"]["octave_gain"] == 0.6
    assert HydrologyDefinition.from_dict(saved) == ENABLED
    saved["relief"]["open"]["amplitude"] = 0.3
    with pytest.raises(ValueError):
        HydrologyDefinition.from_dict(saved)


def basins(boundary, depth_m=20.0, height_range_m=400.0):
    """Flat ground at 100 m with two large and one tiny enclosed area below the 80 m datum."""
    settings = replace(ENABLED, backbone_resolution=32)
    world = WorldDefinition(
        seed=1,
        geometry="flat",
        geography="world",
        width_m=32_000.0,
        height_m=32_000.0,
        boundary=boundary,
        hydrology=settings,
    )
    mesh = water.backbone_mesh(world, settings)
    column, row = (mesh.positions[:, :2] / 1000).astype(int).T
    west = (4 <= column) & (column < 10) & (4 <= row) & (row < 10)
    east = (20 <= column) & (column < 26) & (4 <= row) & (row < 10)
    pit = (column == 15) & (row == 20)
    ground = np.where(west | east | pit, 80.0 - depth_m, 100.0)
    drainage = water.solve_backbone(mesh, ground, 80.0, settings, height_range_m=height_range_m)
    return mesh, drainage, (west, east, pit)


def assert_conserved_and_acyclic(mesh, drainage):
    child = drainage.targets >= 0
    assert np.all(drainage.rank[drainage.targets[child]] < drainage.rank[child])
    assert np.all(drainage.surface_m[drainage.targets[child]] <= drainage.surface_m[child])
    assert drainage.accumulation_m2[~child].sum() == pytest.approx(mesh.areas_m2.sum())


def test_wrapped_world_has_several_oceans_and_keeps_small_basins_inland():
    mesh, drainage, (west, east, pit) = basins("wrap_x")
    assert len(drainage.ocean_groups) == 2
    assert drainage.sea[west].all() and drainage.sea[east].all()
    assert not drainage.sea[pit].any() and drainage.lake[pit].all()
    assert_conserved_and_acyclic(mesh, drainage)


def test_bounded_world_keeps_enclosed_low_ground_inland():
    mesh, drainage, (west, east, _) = basins("bounded")
    assert not drainage.ocean_groups and not drainage.sea.any()
    assert drainage.lake[west].all() and drainage.lake[east].all()
    assert_conserved_and_acyclic(mesh, drainage)


@pytest.mark.parametrize(
    "height_range_m,depression_m,lake",
    [(400.0, 7.0, False), (400.0, 9.0, True), (100.0, 1.5, False), (100.0, 3.0, True)],
)
def test_backbone_lakes_need_depth_scaled_to_the_height_range(height_range_m, depression_m, lake):
    # A pit above the datum, so only its depth below the 100 m rim decides.
    mesh, _, (_, _, pit) = basins("wrap_x")
    ground = np.where(pit, 100.0 - depression_m, 100.0)
    settings = replace(ENABLED, backbone_resolution=32)
    drainage = water.solve_backbone(mesh, ground, 80.0, settings, height_range_m=height_range_m)
    assert drainage.lake[pit].all() == lake


def test_worlds_with_a_tiny_height_range_can_still_be_created():
    world = WorldDefinition(
        seed=42,
        geometry="flat",
        geography="world",
        width_m=4000.0,
        height_m=4000.0,
        height_range_m=2.0,
        sea_level_m=1.0,
        hydrology=ENABLED,
    )
    assert water.generate_backbone(world, ENABLED).drainage.sea.size


SCALES = {
    "earth": {"geometry": "sphere", "geography": "world", "radius_m": 6_371_000.0},
    "4000km": {
        "geometry": "flat",
        "geography": "world",
        "boundary": "wrap_x",
        "width_m": 4_000_000.0,
        "height_m": 4_000_000.0,
    },
    "256km": {"geometry": "flat", "geography": "island", "width_m": 256e3, "height_m": 256e3},
    "16km": {"geometry": "flat", "geography": "island", "width_m": 16e3, "height_m": 16e3},
}


@pytest.mark.parametrize("seed", [42, 7])
@pytest.mark.parametrize("scale", SCALES)
def test_shown_rivers_converge_and_cover_a_small_share_of_land(scale, seed, monkeypatch):
    # A coarser backbone on the globe only, to keep the test short.
    settings = replace(ENABLED, backbone_resolution=32) if scale == "earth" else ENABLED
    world = WorldDefinition(seed=seed, hydrology=settings, **SCALES[scale])
    base, _ = water_model(world)
    drainage, limits = base.drainage, river_thresholds(base)
    major = major_water(world)
    index = {cell_id: i for i, cell_id in enumerate(base.mesh.cell_ids)}
    sources = {index[f.nodes[0]] for f in major.features if f.kind == "river"}
    assert sources
    for i in sources:
        assert drainage.accumulation_m2[i] >= limits["major_river_drainage_area_m2"]
        while drainage.targets[i] >= 0 and not drainage.sea[drainage.targets[i]]:
            i = drainage.targets[i]
        assert drainage.accumulation_m2[i] >= limits["major_system_drainage_area_m2"]
    inflows = np.bincount([drainage.targets[i] for i in sources if drainage.targets[i] >= 0])
    assert inflows.max() > 1  # a confluence
    # Breaching cuts only depressions too shallow to be lakes, so never deeper than that depth.
    lake_depth = max(
        settings.min_lake_depth_m,
        min(
            settings.min_backbone_lake_depth_m,
            water.BACKBONE_LAKE_DEPTH_RANGE_FRACTION * world.height_range_m,
        ),
    )
    for river in (f for f in major.features if f.kind == "river"):
        x, y = np.asarray(river.geometry, float).T
        level = np.asarray(river.surface_m)
        # Exact at cell centres (every other node); elsewhere the relief adds its own bumps.
        centres = field(world, x[::2], y[::2]) * world.height_range_m
        assert np.all(centres - level[::2] < lake_depth)
        if world.geometry == "flat" and np.abs(np.diff(x)).max() < world.width_m / 2:
            ground = field(world, (x[1:] + x[:-1]) / 2, (y[1:] + y[:-1]) / 2) * world.height_range_m
            # 2 m: how far the relief between two nodes can stand above their own heights.
            assert np.all(ground - (level[1:] + level[:-1]) / 2 < lake_depth + 2)

    raster = overview_water_raster(world, major)
    assert 0 < (raster == 3).sum() < 0.1 * (raster != 1).sum()

    # Main stems add a second pixel beside dry rivers only, never over sea or lake.
    monkeypatch.setattr("pixel_world.world_overview_water._STEM_OFFSETS", ((0, 0),))
    thin = overview_water_raster(world, major)
    changed = raster != thin
    assert np.all((thin[changed] == 0) & (raster[changed] == 3))
    assert changed.any() == any(
        drainage.accumulation_m2[i] >= limits["main_stem_drainage_area_m2"] for i in sources
    )

    thresholds = overview_water_document(world, major)["thresholds"]
    assert (thresholds["major_river_cells"], thresholds["major_system_cells"]) == (8, 24)
    assert thresholds["main_stem_cells"] == 48
    assert thresholds["main_stem_drainage_area_m2"] == pytest.approx(
        6 * thresholds["major_river_drainage_area_m2"]
    )


@pytest.mark.parametrize("geography", ["island", "peninsula"])
def test_coasted_worlds_keep_their_sea_edges_and_their_land(geography):
    along = (np.arange(64) + 0.5) / 64 * 10_000.0
    shares = []
    for seed in range(100):
        world = WorldDefinition(
            seed=seed,
            geometry="flat",
            geography=geography,
            width_m=10_000.0,
            height_m=10_000.0,
            hydrology=ENABLED,
        )
        datum = world.sea_level_m / world.height_range_m
        edges = [(along, 0.0), (along, 9999.9), (9999.9, along)]
        if geography == "island":
            edges.append((0.0, along))
        for first, second in edges:
            assert np.all(field(world, first, second) < datum), seed
        shares.append((field(world, along[None, :], along[:, None]) > datum).mean())
    # The old, narrower peninsula falloff leaves less than half of this.
    assert min(shares) > 0.1 and np.mean(shares) > 0.15


def test_enabled_spherical_peninsula_is_wide_enough_for_rivers():
    lon = np.arange(-180.0, 180.0, 4.0)
    lat = np.rad2deg(np.arcsin(np.linspace(-0.99, 0.99, 45)))
    for seed in range(10):
        world = WorldDefinition(
            seed=seed, geography="peninsula", hydrology=ENABLED, **SIZES["sphere"]
        )
        land = field(world, lon[None, :], lat[:, None]) > world.sea_level_m / world.height_range_m
        assert land.mean() > 0.18


def test_very_tall_wrapped_worlds_keep_east_west_relief():
    world = WorldDefinition(
        seed=42,
        geometry="flat",
        geography="world",
        boundary="wrap_x",
        width_m=10_000.0,
        height_m=1_000_000.0,
        hydrology=ENABLED,
    )
    x = np.linspace(0, 10_000, 16, endpoint=False)
    assert np.ptp(field(world, x, 500_000.0)) > 0.01


def test_generated_backbone_lakes_follow_the_height_range():
    world = WorldDefinition(
        seed=1,
        geometry="flat",
        geography="world",
        width_m=64_000.0,
        height_m=64_000.0,
        height_range_m=100.0,
        sea_level_m=20.0,
        hydrology=ENABLED,
    )
    drainage = water.generate_backbone(world, ENABLED).drainage
    depths = [
        (drainage.surface_m - drainage.ground_m)[list(group)].max()
        for group in drainage.lake_groups
    ]
    # 2 m of a 100 m range, where the default 400 m range asks for 8 m.
    assert depths and min(depths) >= 2 and min(depths) < 8


def test_small_worlds_keep_thin_tributaries_beside_their_main_stems(monkeypatch):
    world = WorldDefinition(seed=42, hydrology=ENABLED, **SCALES["16km"])
    base, _ = water_model(world)
    limits = river_thresholds(base)
    river = limits["major_river_drainage_area_m2"]
    assert river == ENABLED.min_river_area_m2 > 8 * base.mesh.areas_m2.mean()
    assert limits["main_stem_drainage_area_m2"] == 6 * river
    assert limits["major_system_drainage_area_m2"] == max(river, 24 * base.mesh.areas_m2.mean())

    major = major_water(world)
    drawn = overview_water_raster(world, major)
    monkeypatch.setattr(wow, "_STEM_OFFSETS", ((0, 0),))
    thin = overview_water_raster(world, major)
    monkeypatch.undo()
    monkeypatch.setattr(
        wow, "river_thresholds", lambda base: limits | {"main_stem_drainage_area_m2": 0.0}
    )
    every = overview_water_raster(world, major)
    assert (drawn != thin).sum() < (every != thin).sum()  # some shown river stays one pixel


@pytest.mark.usefixtures("undisplaced")
def test_main_stems_stay_two_pixels_through_a_filtered_lake():
    settings = replace(ENABLED, major_lake_area_m2=1e12)
    world = WorldDefinition(
        seed=7,
        geometry="flat",
        geography="world",
        width_m=64_000.0,
        height_m=64_000.0,
        hydrology=settings,
    )
    base, _ = water_model(world)
    major = major_water(world)
    raster = overview_water_raster(world, major)
    area = river_thresholds(base)["main_stem_drainage_area_m2"]
    index = {cell_id: i for i, cell_id in enumerate(base.mesh.cell_ids)}
    lakes = {f.feature_id: f for f in base.features if f.kind == "lake"}
    segments = [
        segment
        for _, key, _ in major.crossings
        for node, segment in wow._lake_links(base, lakes[key])
        if base.drainage.accumulation_m2[index[node]] >= area
    ]
    assert segments
    rows, columns = raster.shape
    row, column = wow._line_pixels(world, np.asarray(segments, dtype=float))
    for down, across in wow._STEM_OFFSETS:
        r, c = np.minimum(row + down, rows - 1), np.minimum(column + across, columns - 1)
        assert np.all(raster[r, c] > 0)


@pytest.mark.usefixtures("undisplaced")
def test_wide_river_symbols_wrap_at_the_join():
    world = WorldDefinition(
        seed=42,
        geography="world",
        overview_resolution=16,
        hydrology=HydrologyDefinition(model="hierarchical-v1"),
        **SIZES["wrap"],
    )
    raster = np.zeros((12, 16), dtype=np.uint8)
    last_column = [((3900.0, 500.0), (3900.0, 1500.0))]
    moved = Displacement(water_model(world)[0])
    wow._draw_rivers(world, moved, raster, last_column, wow._STEM_OFFSETS)
    assert raster[:, 0].any() and raster[:, -1].any()
