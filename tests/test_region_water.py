"""Regional water.png and water.json: terrain-aligned, canonical and transactionally published."""

import json
import math
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from pixel_world import region_water, writer
from pixel_world.cli import main
from pixel_world.conditioning import water_model
from pixel_world.displacement import Displacement
from pixel_world.png import read_png
from pixel_world.region_water import (
    GEOMETRY_TOLERANCE_M,
    _capsule,
    _locate,
    _window,
    generate_region_water,
)
from pixel_world.regional import Region
from pixel_world.water_refinement import MIN_HALF_M
from pixel_world.world import HydrologyDefinition, WorldDefinition
from pixel_world.world_overview_water import major_water
from pixel_world.writer import create_project, load_project, write_region
from test_output_readmes import assert_file_table
from test_regional import hashes
from test_world_terrain_water import all_water, disabled, make, positions
from water_json_check import assert_json_matches_png, filled, grid, within

WATER_FILES = ["water.png", "water.json", "water-preview.png"]
NAMES = ["README.md", "heightmap.png", "heightmap.r16", "metadata.json", *WATER_FILES]

DRY = (1212, 1492)  # a window of the flat world below without any water
# Each holds dry land, sea, lake and river pixels.
MIXED = {
    "flat": (make("flat", seed=4), Region(2432, 1424, 200, 200)),
    "wrap": (make("wrap", seed=8), Region(2704, 3616, 200, 200)),
    "sphere": (make("sphere", seed=1), Region(-100, -100, 200, 200, -53.0, -29.6)),
}
# What one feature says the same way in every region that lists it.
CANONICAL = (
    "id",
    "kind",
    "parent_id",
    "downstream_ids",
    "surface_m",
    "area_m2",
    "line",
    "node_surface_m",
    "width_m",
    "drainage_area_m2",
    "outlet_id",
    "dry_connection",
)


def export(path, world, region, **kwargs):
    if not path.exists():
        create_project(path, world)
    return write_region(path, world, region, **kwargs)


def layers(directory):
    category = read_png(directory / "water.png")[0]
    document = json.loads((directory / "water.json").read_bytes())
    return category, {feature["id"]: feature for feature in document["features"]}


def canonical(feature):
    return {key: feature[key] for key in CANONICAL if key in feature}


def rings(features):
    return {
        (key, name, json.dumps(ring))
        for key, f in features.items()
        for name in ("polygons", "banks")
        for ring in f.get(name, [])
    }


@pytest.mark.parametrize("topology", MIXED)
def test_layers_align_with_conditioned_terrain_and_list_their_features(tmp_path, topology):
    world, region = MIXED[topology]
    directory = export(tmp_path / "world", world, region)
    assert sorted(p.name for p in directory.iterdir()) == sorted(NAMES)
    category, features = layers(directory)
    height = read_png(directory / "heightmap.png")[0]
    assert category.shape == height.shape and category.dtype == np.uint8
    assert set(np.unique(category)) == {0, 1, 2, 3}
    preview = read_png(directory / "water-preview.png")[0]
    assert preview.shape == (*height.shape, 3)
    assert (preview[category > 0, 2] > preview[category > 0, 0]).all()

    # The whole-world reference knows nothing about this export's query windows.
    expected, surface = all_water(world).sample(*positions(world, region))
    assert np.array_equal(category, expected)
    step = world.height_range_m / 65535
    wet = category > 0
    assert np.all(world.height_min_m + height[wet] * step <= surface[wet] - step + 1e-9)

    kinds = {feature["kind"] for feature in features.values()}
    assert {"sea", "lake", "river"} <= kinds
    for key, feature in features.items():
        assert feature["id"] == key and isinstance(feature["clipped"], bool)
        referenced = {*feature["upstream_ids"], *feature["downstream_ids"]}
        referenced |= {feature.get("outlet_id")} - {None}
        assert set(feature["outside_region_ids"]) == referenced - set(features)
        for other in set(feature["downstream_ids"]) & set(features):
            # A sea keeps every listed inflow, so links read the same from both ends.
            assert key in features[other]["upstream_ids"]
        if feature["kind"] in ("river", "world-outlet"):
            assert len(feature["line"]) == len(feature["node_surface_m"])
            assert (np.diff(feature["node_surface_m"]) <= 1e-9).all()
            assert feature["drainage_area_m2"] > 0
        if feature["kind"] in ("sea", "lake"):
            assert feature["polygons"] or "dry_connection" in feature
        if feature["kind"] == "sea":  # an ocean names its listed inflows only
            assert set(feature["upstream_ids"]) <= set(features)
        outlines = feature.get("polygons", []) + feature.get("banks", [])
        outlines += [feature["line"]] if "line" in feature else []
        points = np.concatenate([grid(world, region, p) for p in outlines] or [np.zeros((0, 2))])
        if ((points < 0) | (points > (region.width, region.height))).any():
            assert feature["clipped"], key
    assert_json_matches_png(world, region, directory)

    meta = json.loads((directory / "metadata.json").read_bytes())
    document = json.loads((directory / "water.json").read_bytes())
    assert meta["water"]["legend"] == {"0": "dry", "1": "sea", "2": "lake", "3": "river"}
    assert meta["water"]["layers"] == WATER_FILES
    assert meta["water"]["exact_global_drainage"] is False
    assert meta["water"]["model_id"] == document["model_id"] == world.hydrology.model_id(world)
    assert meta["water"]["resolution_m"] == document["resolution_m"]
    assert document["resolution_m"] <= world.hydrology.finest_cell_span_m
    assert meta["water"]["backbone_cell_span_m"] > meta["water"]["resolution_m"]
    assert "water" not in meta["omitted_layers"]
    guide = assert_file_table(directory)
    for text in ("0 = dry, 1 = sea, 2 = lake, 3 = river", "Detailed water of this region"):
        assert text in guide
    assert "Water layers are omitted" not in guide


@pytest.mark.parametrize("topology", MIXED)
def test_terrain_is_identical_with_and_without_water(tmp_path, topology):
    world, region = MIXED[topology]
    path = tmp_path / "world"
    plain = export(path, world, region, water="none")
    before = hashes(plain)
    detailed = export(path, world, region)
    assert detailed != plain and hashes(plain) == before
    for name in ("heightmap.png", "heightmap.r16"):
        assert (plain / name).read_bytes() == (detailed / name).read_bytes()
    assert sorted(p.name for p in plain.iterdir()) == sorted(set(NAMES) - set(WATER_FILES))
    meta = json.loads((plain / "metadata.json").read_bytes())
    assert meta["water"]["status"] == "omitted from this export"
    assert "water" in meta["omitted_layers"]
    assert len(load_project(path).coverage) == 2


# The second one crosses the wrapped join.
@pytest.mark.parametrize(
    "topology,region",
    [(name, region) for name, (_, region) in MIXED.items()] + [("wrap", Region(-190, 0, 200, 200))],
)
def test_tiles_and_overlaps_agree_with_the_whole_region(tmp_path, topology, region):
    world = MIXED[topology][0]
    path = tmp_path / "world"
    half = region.width // 2
    directory = export(path, world, region)
    assert_json_matches_png(world, region, directory)
    whole = layers(directory)
    requests = [
        replace(region, x_m=region.x_m + dx, y_m=region.y_m + dy, width=half, height=half)
        for dy in (0, half)
        for dx in (0, half)
    ]
    tiles = [layers(export(path, world, tile)) for tile in requests]
    assert np.array_equal(
        whole[0], np.block([[tiles[0][0], tiles[1][0]], [tiles[2][0], tiles[3][0]]])
    )
    inner = replace(region, x_m=region.x_m + 50, y_m=region.y_m + 30, width=100, height=90)
    overlap = layers(export(path, world, inner))
    assert np.array_equal(overlap[0], whole[0][30:120, 50:150])

    assert set(whole[1]) == set().union(*(features for _, features in tiles))
    assert rings(whole[1]) == set().union(*(rings(features) for _, features in tiles))
    for _, features in [*tiles, overlap]:
        assert set(features) <= set(whole[1])
        for key, feature in features.items():
            assert canonical(feature) == canonical(whole[1][key])


@pytest.mark.parametrize("topology", MIXED)
def test_order_reopening_and_cache_removal_reproduce_every_file_and_record(tmp_path, topology):
    world, region = MIXED[topology]
    # Overlapping, so the neighbour also stays inside the small sphere's projection limit.
    requests = [region, replace(region, x_m=region.x_m + region.width // 4)]
    for name, order in (("first", requests), ("second", requests[::-1])):
        path = tmp_path / name
        create_project(path, world)
        for request in order:
            water_model.cache_clear()
            before = hashes(path / "regions") if (path / "regions").exists() else {}
            write_region(path, load_project(path).definition, request)
            after = hashes(path / "regions")
            assert all(after[key] == value for key, value in before.items())
    assert hashes(tmp_path / "first") == hashes(tmp_path / "second")
    records = load_project(tmp_path / "first").coverage
    assert len(records) == 2
    for record in records:
        assert sorted(Path(name).name for name, _ in record.artifacts) == sorted(NAMES)
        assert dict(record.artifacts).items() <= hashes(tmp_path / "first").items()
    with pytest.raises(FileExistsError):
        write_region(tmp_path / "first", world, region)


def test_spherical_projections_share_canonical_features(tmp_path):
    world, region = MIXED["sphere"]
    # Two metres of latitude on this sphere: another anchor over the same ground.
    other = replace(region, anchor_lat=region.anchor_lat + 0.12)
    path = tmp_path / "world"
    one, two = (layers(export(path, world, r))[1] for r in (region, other))
    shared = set(one) & set(two)
    assert {one[key]["kind"] for key in shared} == {"sea", "lake", "river"}
    for key in shared:
        assert canonical(one[key]) == canonical(two[key])
    assert rings(one) & rings(two)
    for features in (one, two):
        for feature in features.values():
            outlines = feature.get("polygons", []) + feature.get("banks", [])
            points = feature.get("line", []) + [p for ring in outlines for p in ring]
            assert all(-180 <= lon < 180 and -90 <= lat <= 90 for lon, lat in points)


def test_channel_edge_alone_lists_its_river(tmp_path):
    world, region = MIXED["flat"]
    path = tmp_path / "world"
    category, features = layers(export(path, world, region))
    lines = [grid(world, region, f["line"]) for f in features.values() if "line" in f]
    # River pixels that no centreline enters: only the channel reaches into them.
    rows, columns = np.nonzero((category == 3) & ~within(category.shape, lines, 0.75))
    assert len(rows)
    beside = Region(region.x_m + int(columns[0]), region.y_m + int(rows[0]), 1, 1)
    pixel, listed = layers(export(path, world, beside))
    assert pixel.item() == 3
    assert any(f["kind"] == "river" and (f["banks"] or f["line"]) for f in listed.values())


def test_river_within_the_minimum_width_of_the_region_is_listed(tmp_path):
    world, region = MIXED["flat"]
    path = tmp_path / "world"
    _, features = layers(export(path, world, region))
    for key, feature in sorted(features.items()):
        if feature["kind"] != "river":
            continue
        line = np.array(feature["line"])
        # Points every few centimetres, to measure from pixel squares without the exporter.
        dense = np.concatenate(
            [
                np.linspace(a, b, 2 + int(np.hypot(*(b - a)) * 20))
                for a, b in zip(line[:-1], line[1:], strict=True)
            ]
        )
        banks = [np.array(ring) for ring in feature["banks"]]
        for x, y in np.unique(np.floor(dense + (0.9, 0)).astype(int), axis=0).tolist():
            gap = np.hypot(*np.maximum(abs(dense - (x + 0.5, y + 0.5)) - 0.5, 0).T).min()
            if not 0.2 < gap < 0.7 or any(_locate(world, Region(x, y, 1, 1), ring, closed=True)[0]
                                          for ring in banks):  # fmt: skip
                continue
            listed = layers(export(path, world, Region(x, y, 1, 1)))[1]
            assert key in listed
            return
    raise AssertionError("fixture has no river bank narrower than the minimum width")


@pytest.mark.parametrize("topology", ("flat", "sphere"))
def test_bank_rings_stay_within_tolerance_of_their_reach(topology):
    world = MIXED[topology][0]
    half = 40.0
    if topology == "flat":
        a, b = np.array((1000.0, 1000.0)), np.array((1300.0, 1400.0))
        ring = _capsule(world, a, b, half)
    else:
        a, b = np.array((1.0, 0.0, 0.0)), np.array((math.cos(0.3), math.sin(0.3), 0.0))
        ring = _capsule(world, a, b, half) * world.radius_m
        a, b = a * world.radius_m, b * world.radius_m
    # Vertices and the middle of every edge, against points along the reach.
    t = np.linspace(0, 1, 4001)[:, None]
    course = a + t * (b - a)
    if topology == "sphere":
        course *= world.radius_m / np.linalg.norm(course, axis=1)[:, None]
    middles = (ring[1:] + ring[:-1]) / 2
    if topology == "sphere":  # edges are arcs: bring their middles back onto the sphere
        middles *= world.radius_m / np.linalg.norm(middles, axis=1)[:, None]
    for points in (ring, middles):
        gap = np.array([np.linalg.norm(course - p, axis=1).min() for p in points])
        assert (abs(gap - half) <= GEOMETRY_TOLERANCE_M / 2).all()


def test_window_holds_what_lies_within_the_minimum_width_of_the_region():
    world, region = MIXED["flat"]
    moved = Displacement(water_model(world)[0])
    low, high = _window(world, region, moved)
    x = np.linspace(region.x_m - MIN_HALF_M, region.x_m + region.width + MIN_HALF_M, 1000)
    y = np.linspace(region.y_m - MIN_HALF_M, region.y_m + region.height + MIN_HALF_M, 1000)
    for edge in ((x, y[0]), (x, y[-1]), (x[0], y), (x[-1], y)):
        points = moved.carrier(*edge)
        assert ((points >= low) & (points <= high)).all()


@pytest.mark.parametrize("name", ("flat", "wrap"))
def test_records_repeat_the_model(tmp_path, name):
    world, region = MIXED[name]
    _, features = layers(export(tmp_path / "world", world, region))
    model = {f.feature_id: f for f in generate_region_water(world, region)[2].features}
    sloped = 0
    for key, record in features.items():
        feature = model[key]
        if feature.kind == "sea":
            continue
        if feature.kind == "lake":
            assert record["outlet_id"] == feature.outlet_feature_id
            assert record["area_m2"] == feature.area_m2
            continue
        assert record["width_m"] == feature.width_m
        assert record["drainage_area_m2"] == feature.area_m2
        surface = np.array(record["node_surface_m"])
        assert (surface[0], surface[-1]) == (feature.surface_m[0], feature.surface_m[-1])
        assert np.isclose(surface[:, None], feature.surface_m).any(axis=0).all()
        sloped += surface[0] > surface[-1]
    assert sloped


def test_a_major_lake_has_the_same_area_as_in_the_overview(tmp_path):
    world = WorldDefinition(
        seed=42,
        geometry="flat",
        geography="continent",
        width_m=16000,
        height_m=16000,
        hydrology=HydrologyDefinition(model="hierarchical-v1"),
    )
    base, cells = water_model(world)
    lake = max(
        (f for f in major_water(world).features if f.kind == "lake"), key=lambda f: f.area_m2
    )
    shape = next(s for cell in cells for s in cell.footprints if s.feature_id == lake.feature_id)
    x, y = Displacement(base).real(np.mean(shape.vertices, axis=0)[None, :2])[0]
    region = Region(int(x) - 32, int(y) - 32, 64, 64)
    _, features = layers(export(tmp_path / "world", world, region))
    cells_area = next(
        f.area_m2 for cell in cells for f in cell.inherited if f.feature_id == lake.feature_id
    )
    assert features[lake.feature_id]["area_m2"] == lake.area_m2 != cells_area


def test_a_lake_with_an_outlet_names_it(tmp_path):
    world, region = MIXED["flat"]
    _, features = layers(export(tmp_path / "world", world, region))
    drained = [f for f in features.values() if f["kind"] == "lake" and f["outlet_id"]]
    assert drained and all(f["drainage_area_m2"] > 0 for f in drained)


def test_geometry_over_the_vertex_budget_publishes_nothing(tmp_path, monkeypatch):
    world, region = MIXED["flat"]
    path = tmp_path / "world"
    create_project(path, world)
    before = sorted(tmp_path.rglob("*")), hashes(tmp_path)
    monkeypatch.setattr(region_water, "LIMITS", region_water.LIMITS | {"geometry_vertices": 100})
    water_model.cache_clear()
    with pytest.raises(ValueError, match="water.json geometry exceeds the vertex budget"):
        write_region(path, world, region)
    assert (sorted(tmp_path.rglob("*")), hashes(tmp_path)) == before


def test_wide_rivers_are_outlined_by_their_banks(tmp_path):
    world = replace(
        make("flat", seed=42),
        width_m=4_000_000.0,
        height_m=4_000_000.0,
        hydrology=HydrologyDefinition(model="hierarchical-v1"),
    )
    base, cells = water_model(world)
    rivers = [f for cell in cells for f in cell.inherited if f.kind == "river"]
    river = max(rivers, key=lambda f: (f.width_m, f.area_m2, f.feature_id))
    assert river.width_m > 50
    moved = Displacement(base)
    nodes = moved.points(*np.array(river.geometry[:2]).T)
    x, y = moved.real(nodes.mean(axis=0)[None])[0]
    region = Region(int(x) - 128, int(y) - 128, 256, 256)
    directory = export(tmp_path / "world", world, region)
    category, features = layers(directory)
    assert (category == 3).sum() > 1000 and features[river.feature_id]["banks"]
    assert_json_matches_png(world, region, directory)


def test_backbone_tributaries_are_named_beyond_the_region(tmp_path):
    world = MIXED["wrap"][0]
    base, cells = water_model(world)
    rivers = {f.feature_id: f for cell in cells for f in cell.inherited if f.kind == "river"}
    joined = sorted({d for f in rivers.values() for d in f.downstream_ids if d in rivers})
    # A small window on a river's lower reach: whatever flows into it joins far upstream.
    moved = Displacement(base)
    nodes = moved.points(*np.array(rivers[joined[0]].geometry[-2:]).T)
    x, y = moved.real(nodes.mean(axis=0)[None])[0]
    region = Region(int(x) - 8, int(y) - 8, 16, 16)
    features = layers(export(tmp_path / "world", world, region))[1]
    assert any(set(f["upstream_ids"]) & set(f["outside_region_ids"]) for f in features.values())


def test_dry_lake_connection_is_recorded_but_not_drawn(tmp_path):
    world, region = make("wrap", seed=4), Region(2200, 2200, 200, 200)
    # With the shared settings every new lake drains enough for a visible river.
    world = replace(world, hydrology=replace(world.hydrology, min_river_area_m2=200_000.0))
    category, features = layers(export(tmp_path / "world", world, region))
    lakes = [f for f in features.values() if "dry_connection" in f]
    assert lakes and all(f["kind"] == "lake" and f["outlet_id"] is None for f in lakes)
    outlines, lines, connections = [], [], []
    for feature in features.values():
        for points in (*feature.get("polygons", []), *feature.get("banks", [])):
            outlines.append(grid(world, region, points))
        if "line" in feature:
            lines.append(grid(world, region, feature["line"]))
        if "dry_connection" in feature:
            connections.append(grid(world, region, feature["dry_connection"]["line"]))
    shape = category.shape
    wet = within(shape, [np.vstack((ring, ring[:1])) for ring in outlines], 1.0)
    for ring in outlines:
        wet |= filled(shape, ring)
    wet |= within(shape, lines, 1.75)
    dry = within(shape, connections, 0.5) & ~wet
    assert dry.any() and not category[dry].any()


def test_dry_region_is_a_complete_result(tmp_path):
    world = MIXED["flat"][0]
    directory = export(tmp_path / "world", world, Region(*DRY, 64, 64))
    category, features = layers(directory)
    assert category.shape == (64, 64) and not category.any() and not features
    meta = json.loads((directory / "metadata.json").read_bytes())
    assert meta["water"]["status"] == "included: detailed water"
    assert meta["water"]["coverage"] and meta["water"]["omitted_by_presentation"] == {}


def test_auto_means_none_without_hydrology(tmp_path):
    world = disabled(MIXED["flat"][0])
    path = tmp_path / "world"
    directory = export(path, world, Region(0, 0, 16, 16))
    assert not (directory / "water.png").exists()
    with pytest.raises(FileExistsError):  # resolved before hashing: the same request
        write_region(path, world, Region(0, 0, 16, 16), water="none")


@pytest.mark.parametrize(
    "enabled,water",
    [(False, "detailed"), (True, "exact"), (True, "major"), (True, "coarse"), (False, "x")],
)
def test_unsupported_water_fails_before_generation_or_writes(
    tmp_path, monkeypatch, capsys, enabled, water
):
    world = MIXED["flat"][0] if enabled else disabled(MIXED["flat"][0])
    path = tmp_path / "world"
    create_project(path, world)
    before = sorted(tmp_path.rglob("*")), hashes(tmp_path)
    for name in ("generate_region", "generate_region_water"):
        monkeypatch.setattr(writer, name, lambda *args: pytest.fail("generated"))
    with pytest.raises(ValueError, match="unavailable.*(none|hierarchical)"):
        write_region(path, world, Region(0, 0, 16, 16), water=water)
    args = ["region-export", "--project", str(path), "--x", "0", "--y", "0", "--water", water]
    with pytest.raises(SystemExit):
        main(args)
    assert "unavailable" in capsys.readouterr().err
    assert (sorted(tmp_path.rglob("*")), hashes(tmp_path)) == before


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
def test_interrupted_file_write_keeps_earlier_exports(tmp_path, monkeypatch, name, error):
    world, region = MIXED["wrap"]
    path = tmp_path / "world"
    export(path, world, replace(region, width=16, height=16))
    before = sorted(tmp_path.rglob("*")), hashes(tmp_path)
    original = Path.open

    def fail(self, mode="r", *args, **kwargs):
        if self.name == name and "w" in mode:
            with original(self, "wb") as stream:
                stream.write(b"partial")
            raise error("write failed")
        return original(self, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail)
    with pytest.raises(error):
        write_region(path, world, replace(region, width=16, height=24))
    assert (sorted(tmp_path.rglob("*")), hashes(tmp_path)) == before


@pytest.mark.parametrize("target", ["replace", "write_coverage"])
def test_failed_rename_or_index_commit_keeps_earlier_exports(tmp_path, monkeypatch, target):
    world, region = MIXED["wrap"]
    path = tmp_path / "world"
    export(path, world, replace(region, width=16, height=16))
    before = sorted(tmp_path.rglob("*")), hashes(tmp_path)

    def fail(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(writer.os if target == "replace" else writer, target, fail)
    with pytest.raises(KeyboardInterrupt):
        write_region(path, world, replace(region, width=16, height=24))
    assert (sorted(tmp_path.rglob("*")), hashes(tmp_path)) == before


def test_shapes_are_located_by_area_not_by_their_vertices():
    world = MIXED["flat"][0]
    region = Region(100, 100, 50, 50)

    def meets(points, buffer=0.0, closed=False):
        return _locate(world, region, np.asarray(points, float), buffer, closed=closed)

    assert meets([(0, 125), (500, 125)]) == (True, True)  # crosses with both ends outside
    assert meets([(110, 110), (140, 140)]) == (True, False)
    assert meets([(0, 90), (500, 90)], 9.0)[0] is False
    assert meets([(0, 90), (500, 90)], 10.0)[0] is True  # the channel edge reaches in
    assert meets([(0, 180), (180, 0)])[0] is False  # its box overlaps, the line misses
    around = [(0, 0), (900, 0), (900, 900), (0, 900)]
    assert meets(around, closed=True) == (True, True)
    assert meets([(160, 100), (900, 100), (900, 900)], closed=True)[0] is False
    assert meets([(125, 125)])[0] is True
    wrapped = MIXED["wrap"][0]
    across = np.array(((3990.0, 10.0), (14.0, 10.0)))
    assert _locate(wrapped, Region(0, 0, 8, 20), across)[0] is True
    assert _locate(wrapped, Region(2000, 0, 8, 20), across)[0] is False  # not the long way
    assert _locate(wrapped, Region(4004, 0, 8, 20), across)[0] is True  # a whole turn on
