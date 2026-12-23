import hashlib
import json
from collections import deque
from dataclasses import replace
from functools import cache
from pathlib import Path

import numpy as np
import pytest

from pixel_world import writer
from pixel_world.cli import main
from pixel_world.conditioning import WaterConditioner, water_model
from pixel_world.displacement import Displacement
from pixel_world.overview import generate_overview, overview_shape, world_to_overview
from pixel_world.png import read_png
from pixel_world.regional import Region
from pixel_world.water_refinement import polygon_area
from pixel_world.world import HydrologyDefinition, WorldDefinition
from pixel_world.world_overview_water import (
    _line_pixels,
    _tolerance_m,
    check_overview_water,
    major_water,
    overview_water_document,
    overview_water_preview,
    overview_water_raster,
    river_thresholds,
)
from pixel_world.writer import create_project, load_project, write_overview, write_region

TOPOLOGIES = ["bounded", "wrap_x", "sphere"]
NAMES = ["heightmap.png", "water.png", "water.json", "water-preview.png", "metadata.json"]
NAMES.append("README.md")


@cache
def make(topology, **settings):
    """Small worlds with a sea, lakes, major rivers and filtered rivers, all subpixel wide."""
    sphere = topology == "sphere"
    hydrology = {
        "model": "hierarchical-v1",
        "backbone_resolution": 8 if sphere else 16,
        "min_river_area_m2": 100_000,
        "major_river_cells": 8 if sphere else 2,  # about 1 km2 and 0.5 km2 of backbone cells
        "major_system_cells": 8 if sphere else 2,  # no system filtering beyond the river's own
        "major_lake_area_m2": 100_000,
    } | settings
    size = (
        {"geometry": "sphere", "radius_m": 2000.0}
        if sphere
        else {"geometry": "flat", "width_m": 8000.0, "height_m": 8000.0, "boundary": topology}
    )
    return WorldDefinition(
        seed=3,
        geography="world",
        overview_resolution=32,
        hydrology=HydrologyDefinition(**hydrology),
        **size,
    )


def hashes(path):
    return {
        item.relative_to(path).as_posix(): hashlib.sha256(item.read_bytes()).hexdigest()
        for item in path.rglob("*")
        if item.is_file()
    }


def connected(water, start, goal, wraps):
    """Whether two water pixels join through 8-neighbouring water pixels."""
    rows, columns = water.shape
    seen, queue = {start}, deque([start])
    while queue:
        row, column = queue.popleft()
        if (row, column) == goal:
            return True
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                r, c = row + dr, column + dc
                c = c % columns if wraps else c
                if 0 <= r < rows and 0 <= c < columns and water[r, c] and (r, c) not in seen:
                    seen.add((r, c))
                    queue.append((r, c))
    return False


def placed(world, position):
    """Where a saved (carrier) position lies in the world."""
    moved = Displacement(water_model(world)[0])
    at = moved.points(*np.asarray(position, dtype=float)[:2, None])
    return tuple(float(v[0]) for v in moved.positions(moved.real(at, _tolerance_m(world))))


def pixel(world, position):
    position = placed(world, position)
    rows, columns = overview_shape(world)
    column, row = world_to_overview(world, *position) if world.geometry == "sphere" else (0, 0)
    if world.geometry == "flat":
        column = position[0] / world.width_m * columns
        row = position[1] / world.height_m * rows
    column = int(column) % columns if world.boundary == "wrap_x" else int(column)
    if world.geometry == "sphere":
        column %= columns
    return min(int(row), rows - 1), min(column, columns - 1)


def test_lakes_are_thresholded_and_recorded_with_the_area_of_their_outline():
    base, cells = water_model(make("bounded"))
    areas = {}
    for cell in cells:
        for shape in cell.footprints:
            if shape.kind == "lake":
                x, y = np.asarray(shape.vertices)[:, :2].T
                area = abs(x @ np.roll(y, -1) - y @ np.roll(x, -1)) / 2
                areas[shape.feature_id] = areas.get(shape.feature_id, 0.0) + area
    lake, outline, drained = next(
        (f.feature_id, areas[f.feature_id], f.area_m2)
        for cell in cells
        for f in cell.inherited
        if f.kind == "lake" and areas.get(f.feature_id, f.area_m2) < 0.99 * f.area_m2
    )
    # A threshold between the two areas leaves the lake out; one below the outline keeps it.
    for threshold, listed in (((outline + drained) / 2, False), (0.999 * outline, True)):
        world = make("bounded", major_lake_area_m2=threshold)
        document = overview_water_document(world, major_water(world))
        records = {record["id"]: record for record in document["features"]}
        assert (lake in records) == listed
    assert records[lake]["area_m2"] == pytest.approx(outline)


@pytest.mark.parametrize("topology", TOPOLOGIES)
def test_thresholds_filter_presentation_and_never_leave_dangling_references(topology):
    world = make(topology)
    settings = world.hydrology
    base, cells = water_model(world)
    river_area = river_thresholds(base)["major_river_drainage_area_m2"]
    physical = {f.feature_id: f for cell in cells for f in cell.inherited}
    major = major_water(world)
    shown = {f.feature_id for f in major.features}
    hidden = {key for key, f in physical.items() if f.width_m > 0 and f.area_m2 < river_area}
    assert hidden and not hidden & shown  # still in the model, only filtered from the image
    assert dict(major.omitted)["river"] == len(hidden)
    for key, feature in physical.items():
        if feature.kind == "sea":
            assert key in shown
        elif feature.kind == "lake":
            outline = sum(
                polygon_area(base, s.vertices)
                for cell in cells
                for s in cell.footprints
                if s.feature_id == key
            )
            assert (key in shown) == (outline >= settings.major_lake_area_m2)
        elif feature.width_m > 0:
            assert (key in shown) == (feature.area_m2 >= river_area)

    document = overview_water_document(world, major)
    records = {record["id"]: record for record in document["features"]}
    assert set(records) == shown
    marked = 0
    for key, record in records.items():
        references = record["downstream_ids"] + record["upstream_ids"]
        references += [record["outlet_id"]] if record.get("outlet_id") else []
        assert set(references) <= shown, key
        if record["kind"] == "lake":
            outlet = physical[key].outlet_feature_id
            assert outlet in (record["outlet_id"], record["omitted_outlet_id"])
            assert set(record["downstream_ids"] + record["omitted_downstream_ids"]) == set(
                physical[key].downstream_ids
            )
        omitted = record["omitted_downstream_ids"] + record["omitted_upstream_ids"]
        assert not set(omitted) & shown
        marked += len(omitted)
        downstream = record["downstream_ids"] + record["omitted_downstream_ids"]
        assert set(physical[key].downstream_ids) <= set(downstream)
        if record["kind"] == "river":
            assert record["width_m"] == physical[key].width_m
            assert len(record["line"]) == len(record["node_surface_m"])
        if record["kind"] in ("sea", "lake"):
            assert record["polygons"] and "surface_m" in record
    assert marked and document["omitted_by_presentation"]["river"] == len(hidden)
    assert document["exact_global_drainage"] is False


@pytest.mark.parametrize("topology", TOPOLOGIES)
def test_subpixel_rivers_are_unbroken_symbols_below_sea_and_lake(topology):
    world = make(topology)
    rows, columns = overview_shape(world)
    major = major_water(world)
    water = overview_water_raster(world, major)
    assert water.shape == (rows, columns) and water.dtype == np.uint8
    assert set(np.unique(water)) == {0, 1, 2, 3}
    wraps = world.geometry == "sphere" or world.boundary == "wrap_x"
    pixel_span = 4000 * np.pi / columns if topology == "sphere" else world.width_m / columns
    rivers = [f for f in major.features if f.kind == "river"]
    assert rivers
    for river in rivers:
        assert river.width_m < pixel_span  # symbolic on the image, physical in the data
        ends = [pixel(world, river.geometry[0]), pixel(world, river.geometry[-1])]
        assert water[ends[0]] and water[ends[1]], river.feature_id
        assert connected(water, *ends, wraps), river.feature_id

    # Sea and lake keep precedence over every symbol at the pixel centres they physically cover.
    x, y = (np.arange(columns) + 0.5) / columns, (np.arange(rows) + 0.5) / rows
    if topology == "sphere":
        first, second = -180 + 360 * x[None, :], 90 - 180 * y[:, None]
    else:
        first, second = x[None, :] * world.width_m, y[:, None] * world.height_m
    base, cells = water_model(world)
    physical = WaterConditioner(base, cells=cells).sample(first, second)[0]
    assert (water[physical == 1] == 1).all()
    lakes = dict(major.omitted)["lake"] == 0
    assert not lakes or (water[physical == 2] == 2).all()
    assert np.count_nonzero(water == 3) > np.count_nonzero(physical == 3)


@pytest.mark.parametrize("topology,seed", [("bounded", 3), ("wrap_x", 3), ("sphere", 32)])
def test_river_stays_continuous_through_a_filtered_lake(topology, seed):
    world = replace(make(topology, major_lake_area_m2=1e12), seed=seed)
    major = major_water(world)
    shown = {f.feature_id for f in major.features}
    assert not any(f.kind == "lake" for f in major.features)
    assert dict(major.omitted)["lake"] and major.crossings
    water = overview_water_raster(world, major)
    wraps = world.geometry == "sphere" or world.boundary == "wrap_x"
    base, cells = water_model(world)
    physical = {f.feature_id: f for cell in cells for f in cell.inherited}
    checked = 0
    for source, target in major.links:
        lake = physical[target]
        if source in shown and lake.kind == "lake" and lake.outlet_feature_id in shown:
            outlet = physical[lake.outlet_feature_id]
            start = pixel(world, physical[source].geometry[0])
            assert connected(water, start, pixel(world, outlet.geometry[-1]), wraps)
            checked += 1
    assert checked


@pytest.mark.parametrize(
    "boundary,segment",
    [
        ("wrap_x", ((7990.0, 4000.0), (10.0, 4100.0))),
        ("sphere", ((179.0, 10.0), (-179.0, 12.0))),
        ("sphere", ((0.0, 80.0), (180.0, 80.0))),  # over the north pole
        ("sphere", ((10.0, -80.0), (-170.0, -79.0))),
    ],
)
def test_symbols_cross_the_join_and_poles_the_short_way(boundary, segment):
    world = make(boundary)
    rows, columns = overview_shape(world)
    row, column = _line_pixels(world, np.asarray([segment]))
    assert (abs(np.diff(row)) <= 1).all()
    step = abs(np.diff(column))
    step = np.minimum(step, columns - step)
    over_pole = boundary == "sphere" and abs(segment[0][1]) == 80
    if over_pole:
        # One jump of half the edge row is the pole itself.
        assert (row[:-1][step > 1] == row[1:][step > 1]).all()
        assert set(row[:-1][step > 1]) <= {0, rows - 1}
    else:
        assert (step <= 1).all()
        assert len(set(column)) <= 3  # not the long way round the world


def test_bounded_symbol_stops_at_the_world_edge():
    world = make("bounded")
    row, column = _line_pixels(world, np.asarray([((7900.0, 100.0), (8000.0, 100.0))]))
    assert column.max() == overview_shape(world)[1] - 1 and column.min() > 0 and set(row) == {0}


def test_preview_shades_terrain_and_colours_water_blue():
    height = np.asarray([[0, 65535], [32768, 32768]], dtype=np.uint16)
    water = np.asarray([[0, 0], [1, 3]], dtype=np.uint8)
    image = overview_water_preview(height, water)
    assert image[0, 0].tolist() == [0, 0, 0] and image[0, 1].tolist() == [255, 255, 255]
    for colour in image[1]:
        assert colour[2] > colour[0]


@pytest.mark.parametrize("topology", TOPOLOGIES)
def test_variants_share_terrain_and_coexist_in_either_order(tmp_path, topology):
    world = make(topology)
    anchor = {"anchor_lon": 0, "anchor_lat": 0} if topology == "sphere" else {}
    pixels = generate_overview(world)
    for name, order in (("first", ("none", "major")), ("second", ("major", "none"))):
        path = tmp_path / name
        create_project(path, world)
        write_region(path, world, Region(0, 0, 8, 8, **anchor))
        for water in order:
            before = hashes(path)
            write_overview(path, world, pixels, water=water)
            after = hashes(path)
            assert all(after[k] == v for k, v in before.items() if k != "coverage.json")
    one, two = tmp_path / "first", tmp_path / "second"
    assert hashes(one) == hashes(two)

    terrain, major = one / "overview", one / "overview-major"
    assert sorted(p.name for p in terrain.iterdir()) == [
        "README.md",
        "heightmap.png",
        "metadata.json",
    ]
    assert sorted(p.name for p in major.iterdir()) == sorted(NAMES)
    assert (terrain / "heightmap.png").read_bytes() == (major / "heightmap.png").read_bytes()
    records = {r.area_id: dict(r.artifacts) for r in load_project(one).coverage}
    assert list(records) == sorted(records) and {"overview", "overview-major"} <= set(records)
    assert records["overview-major"] == {
        f"overview-major/{n}": hashes(one)[f"overview-major/{n}"] for n in NAMES
    }

    plain = json.loads((terrain / "metadata.json").read_bytes())
    meta = json.loads((major / "metadata.json").read_bytes())
    for key in ("projection", "reference_samples", "rows", "columns", "world_id"):
        assert plain[key] == meta[key]
    assert "water" not in meta["omitted_layers"] and "water" in plain["omitted_layers"]
    assert meta["water"]["legend"] == {"0": "dry", "1": "sea", "2": "lake", "3": "river"}
    assert meta["water"]["model_id"] == world.hydrology.model_id(world)
    assert meta["water"]["exact_global_drainage"] is False
    assert meta["water"]["thresholds"]["major_lake_area_m2"] == 100_000
    assert meta["water"]["omitted_by_presentation"]["river"] > 0
    water, depth, colour = read_png(major / "water.png")
    assert (depth, colour) == (8, 0) and water.shape == pixels.shape
    assert read_png(major / "water-preview.png")[0].shape == (*pixels.shape, 3)
    document = json.loads((major / "water.json").read_bytes())
    assert document["model_id"] == meta["water"]["model_id"]

    guide = (major / "README.md").read_text()
    for name in NAMES:
        assert f"[{name}]({name})" in guide
    for text in (
        "0 = dry, 1 = sea, 2 = lake, 3 = river",
        "symbolic",
        "Major water only",
        "not absent from the world",
        "Terrain is conditioned",
        "Exact global drainage is\nnot available",
        world.hydrology.model_id(world),
    ):
        assert text in guide
    assert "Water layers are omitted" not in guide

    before = hashes(tmp_path)
    for water_mode in ("none", "major"):
        with pytest.raises(FileExistsError):
            write_overview(one, world, pixels, water=water_mode)
    assert hashes(tmp_path) == before


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("error", [OSError, KeyboardInterrupt])
def test_interrupted_file_write_leaves_the_project_unchanged(tmp_path, monkeypatch, name, error):
    world, path, pixels = published(tmp_path)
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
        write_overview(path, world, pixels, water="major")
    assert (sorted(tmp_path.rglob("*")), hashes(tmp_path)) == before


def published(tmp_path):
    """A project that already holds a region and the terrain-only overview."""
    world = make("bounded")
    path = tmp_path / "world"
    pixels = generate_overview(world)
    create_project(path, world)
    write_region(path, world, Region(0, 0, 8, 8))
    write_overview(path, world, pixels)
    return world, path, pixels


@pytest.mark.parametrize("target", ["replace", "index"])
def test_failed_rename_or_index_commit_rolls_back(tmp_path, monkeypatch, target):
    world, path, pixels = published(tmp_path)
    before = sorted(tmp_path.rglob("*")), hashes(tmp_path)

    def fail(*args):
        raise KeyboardInterrupt

    if target == "replace":
        monkeypatch.setattr(writer.os, "replace", fail)
    else:
        monkeypatch.setattr(writer, "write_coverage", fail)
    with pytest.raises(KeyboardInterrupt):
        write_overview(path, world, pixels, water="major")
    assert (sorted(tmp_path.rglob("*")), hashes(tmp_path)) == before


def test_interrupt_after_the_index_commit_keeps_indexed_files(tmp_path, monkeypatch):
    world, path, pixels = published(tmp_path)
    original = writer.write_coverage

    def commit_then_interrupt(*args):
        original(*args)
        raise KeyboardInterrupt

    monkeypatch.setattr(writer, "write_coverage", commit_then_interrupt)
    with pytest.raises(KeyboardInterrupt):
        write_overview(path, world, pixels, water="major")
    record = next(r for r in load_project(path).coverage if r.area_id == "overview-major")
    assert dict(record.artifacts) == {k: hashes(path)[k] for k, _ in record.artifacts}


@pytest.mark.parametrize(
    "enabled,water",
    [(False, "major"), (True, "detailed"), (True, "exact"), (True, "coarse"), (False, "x")],
)
def test_unsupported_water_fails_before_generation_or_writes(
    tmp_path, monkeypatch, capsys, enabled, water
):
    world = make("bounded")
    if not enabled:
        world = replace(world, hydrology=HydrologyDefinition())
    path = tmp_path / "world"
    pixels = generate_overview(world)
    create_project(path, world)
    before = sorted(tmp_path.rglob("*")), hashes(tmp_path)
    for name in ("major_water", "overview_water_raster"):
        monkeypatch.setattr(writer, name, lambda *args: pytest.fail("generated"))
    monkeypatch.setattr(
        "pixel_world.world_cli.generate_overview", lambda *args: pytest.fail("generated")
    )
    with pytest.raises(ValueError, match="(unavailable).*(none|hierarchical)"):
        write_overview(path, world, pixels, water=water)
    with pytest.raises(SystemExit):
        main(["world-overview", "--project", str(path), "--water", water])
    assert "unavailable" in capsys.readouterr().err
    assert (sorted(tmp_path.rglob("*")), hashes(tmp_path)) == before


def components(water, wraps):
    """8-connected component label of every water pixel, -1 on dry ones."""
    rows, columns = water.shape
    labels = np.full(water.shape, -1)
    for count, start in enumerate(zip(*np.nonzero(water), strict=True)):
        if labels[start] >= 0:
            continue
        labels[start] = count
        stack = [start]
        while stack:
            row, column = stack.pop()
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    r, c = row + dr, column + dc
                    c = c % columns if wraps else c
                    if 0 <= r < rows and 0 <= c < columns and water[r, c] and labels[r, c] < 0:
                        labels[r, c] = count
                        stack.append((r, c))
    return labels


def node_pixel(world, base, index):
    """The overview pixel of a backbone cell centre."""
    point = base.mesh.positions[index]
    if world.geometry == "sphere":
        x, y, z = point
        lon = np.rad2deg(np.arctan2(y, x))
        return pixel(world, (lon, np.rad2deg(np.arctan2(z, np.hypot(x, y)))))
    return pixel(world, point[:2])


def test_major_paths_through_selected_lakes_are_unbroken():
    world = replace(
        make("sphere", backbone_resolution=8, major_river_cells=4, major_system_cells=4),
        seed=3,
        overview_resolution=256,
    )
    base, _ = water_model(world)
    major = major_water(world)
    assert any(f.kind == "lake" for f in major.features)
    labels = components(overview_water_raster(world, major), wraps=True)
    drainage = base.drainage
    checked = 0
    for i, j in enumerate(drainage.targets):
        large = (
            drainage.accumulation_m2[i] >= river_thresholds(base)["major_river_drainage_area_m2"]
        )
        if j < 0 or not large or drainage.sea[i]:
            continue
        ends = labels[node_pixel(world, base, i)], labels[node_pixel(world, base, j)]
        assert ends[0] >= 0 and ends[0] == ends[1], (base.mesh.cell_ids[i], ends)
        checked += 1
    assert checked


@pytest.mark.parametrize("below", ["dry", "sea"])
def test_lake_symbol_shows_on_dry_pixels_and_never_covers_sea(below):
    world = make("bounded")
    major = major_water(world)
    lake = next(f for f in major.features if f.kind == "lake")
    seas = tuple(f for f in major.features if f.kind == "sea")
    footprints = tuple(s for s in major.footprints if s.kind == "sea")
    major = replace(major, features=seas, footprints=footprints, crossings=())
    bare = overview_water_raster(world, major)
    row, column = np.argwhere(bare == {"dry": 0, "sea": 1}[below])[0]
    size = world.width_m / overview_shape(world)[1]
    point = ((column + 0.5) * size, (row + 0.5) * size)
    # A lake of one node: only its symbol can colour the pixel.
    speck = replace(lake, nodes=lake.nodes[:1], geometry=(point,))
    water = overview_water_raster(world, replace(major, features=(*seas, speck)))
    assert water[row, column] == {"dry": 2, "sea": 1}[below]


def test_every_modelled_sea_has_a_pixel_however_small():
    world = replace(make("bounded"), seed=2, overview_resolution=8)
    base, _ = water_model(world)
    major = major_water(world)
    water = overview_water_raster(world, major)
    index = {cell_id: i for i, cell_id in enumerate(base.mesh.cell_ids)}
    seas = [f for f in major.features if f.kind == "sea"]
    assert len(seas) > 1
    for sea in seas:
        assert any(water[node_pixel(world, base, index[n])] == 1 for n in sea.nodes)


def test_terminal_basin_is_listed_as_the_end_of_a_major_river(monkeypatch):
    def all_above_sea(world, first, second, rng):
        # No ocean: a tilted globe whose lowest cell must terminate the network.
        first, second = np.broadcast_arrays(first, second)
        return 0.5 + 0.2 * np.sin(np.deg2rad(second)) + 0.05 * np.cos(np.deg2rad(first))

    monkeypatch.setattr("pixel_world.overview.geography_field", all_above_sea)
    water_model.cache_clear()
    try:
        world = make("sphere", major_river_cells=5, major_system_cells=5)
        major = major_water(world)
        records = {r["id"]: r for r in overview_water_document(world, major)["features"]}
    finally:
        water_model.cache_clear()
    basins = [r for r in records.values() if r["kind"] == "terminal-basin"]
    assert basins and not any(r["kind"] == "sea" for r in records.values())
    for basin in basins:
        assert basin["upstream_ids"]
        for river in basin["upstream_ids"]:
            assert basin["id"] in records[river]["downstream_ids"]


def test_lines_through_a_filtered_lake_name_it():
    world = make("sphere", major_lake_area_m2=1e12)  # its filtered lakes span several cells
    records = overview_water_document(world, major_water(world))["features"]
    entries = [(r, e) for r in records for e in r.get("lines_through_omitted_lake", ())]
    assert entries
    for record, entry in entries:
        assert entry["lake_id"].startswith("lake:") and len(entry["line"]) >= 2
        assert entry["lake_id"] in record["omitted_upstream_ids"]


@pytest.mark.parametrize("mode", [0o2750, 0o2775])
def test_published_directories_keep_the_project_mode_with_setgid(tmp_path, mode):
    world = make("bounded")
    path = tmp_path / "world"
    create_project(path, world)
    path.chmod(mode)
    region = write_region(path, world, Region(0, 0, 8, 8))
    write_overview(path, world, generate_overview(world), water="major")
    for directory in (region, path / "overview-major"):
        assert directory.stat().st_mode & 0o7777 == mode


@pytest.mark.parametrize("water", ["none", "major"])
def test_unindexed_overview_directory_is_refused_and_never_touched(tmp_path, water):
    world = make("bounded")
    path = tmp_path / "world"
    create_project(path, world)
    # What a hard kill between the rename and the index commit can leave, here even empty.
    (path / ("overview" if water == "none" else "overview-major")).mkdir()
    before = sorted(tmp_path.rglob("*")), hashes(tmp_path)
    with pytest.raises(FileExistsError, match="not indexed.*delete it by hand"):
        write_overview(path, world, generate_overview(world), water=water)
    assert (sorted(tmp_path.rglob("*")), hashes(tmp_path)) == before


def test_unindexed_region_directory_says_how_to_retry(tmp_path):
    world = make("bounded")
    path = tmp_path / "world"
    create_project(path, world)
    empty = (path / "coverage.json").read_bytes()
    directory = write_region(path, world, Region(0, 0, 8, 8))
    (path / "coverage.json").write_bytes(empty)
    with pytest.raises(FileExistsError, match="not indexed.*delete it by hand"):
        write_region(path, world, Region(0, 0, 8, 8))
    assert directory.is_dir()


def test_interrupt_right_after_the_rename_rolls_back_and_can_be_retried(tmp_path, monkeypatch):
    world, path, pixels = published(tmp_path)
    before = sorted(tmp_path.rglob("*")), hashes(tmp_path)
    original = writer.os.replace

    def rename_then_interrupt(source, target):
        original(source, target)
        if Path(target).name == "overview-major":
            raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(writer.os, "replace", rename_then_interrupt)
        with pytest.raises(KeyboardInterrupt):
            write_overview(path, world, pixels, water="major")
    assert (sorted(tmp_path.rglob("*")), hashes(tmp_path)) == before
    write_overview(path, world, pixels, water="major")


def test_water_mode_check_accepts_the_two_variants():
    check_overview_water(make("bounded"), "none")
    check_overview_water(make("bounded"), "major")
    check_overview_water(replace(make("bounded"), hydrology=HydrologyDefinition()), "none")
