"""Major roads: the lines of the overview and the regions that follow them."""

import json
from types import SimpleNamespace

import numpy as np
import pytest
from typer.testing import CliRunner

from pixel_world import major_roads, roads
from pixel_world.cli import app
from pixel_world.major_roads import _links, _moves, _pixels_of, _spread, major_lines, overview_roads
from pixel_world.png import read_png
from pixel_world.settlements import TOWN, Sites, _geography, major_tiles
from pixel_world.world import HydrologyDefinition, WorldDefinition
from pixel_world.writer import (
    _water_overview,
    load_project,
    project_major_roads,
    write_coverage,
)
from test_settlements import sized


def _world(seed: int = 42, **kwargs) -> WorldDefinition:
    values = {
        "seed": seed,
        "geometry": "flat",
        "geography": "world",
        "width_m": 64_000,
        "height_m": 48_000,
        "overview_resolution": 128,
        "hydrology": HydrologyDefinition(model="hierarchical-v1", backbone_resolution=16),
    }
    return WorldDefinition(**(values | kwargs))


SPHERE = {"geometry": "sphere", "radius_m": 12_000, "width_m": None, "height_m": None}
WORLDS = {"flat": _world(), "wrap": _world(7, boundary="wrap_x"), "sphere": _world(3, **SPHERE)}


@pytest.fixture
def box_nodes(monkeypatch):
    """No town in any tile, so that every node is a crossroads. The town search is slow."""
    monkeypatch.setattr("pixel_world.settlements.Sites.at", lambda self, kind, tile: None)


@pytest.mark.parametrize("name", WORLDS)
def test_lines_join_major_tiles_over_dry_land(name: str, box_nodes) -> None:
    world = WORLDS[name]
    pixels, water, _ = _water_overview(world)
    lines = major_lines(world, pixels, water)
    assert len(lines) > 2
    majors = set(major_tiles(_geography(world)))
    pairs = [(line.start, line.end) for line in lines]
    assert pairs == sorted(set(pairs))
    assert all(a < b and {a, b} <= majors for a, b in pairs)

    records, mask, preview = overview_roads(world, lines, pixels, water)
    assert mask.shape == water.shape and preview.shape == (*water.shape, 3)
    assert set(np.unique(mask).tolist()) == {0, 3}
    assert not np.isin(water[mask > 0], (1, 2)).any()
    for record in records:
        for part in record["lines"]:
            points = np.array(part)
            row, column = _pixels_of(points, water.shape)
            assert (mask[row, column] == 3).all()
            # No jump where the map wraps, and no gap.
            assert np.hypot(*np.diff(points, axis=0).T).max(initial=0) < 4
    # Not straight from node to node.
    bends = []
    for record in records:
        points = np.array(max(record["lines"], key=len))
        length = np.hypot(*np.diff(points, axis=0).T).sum()
        bends.append(length / max(np.hypot(*(points[-1] - points[0])), 1e-9))
    assert np.median(bends) > 1.01


def test_links_keep_to_neighbours_and_go_round_water() -> None:
    world = _world()
    shape = (96, 128)
    cost = np.ones(shape)
    cost[:60, 60:64] = np.inf  # a lake between the first two starts, open below
    starts = [row * shape[1] + column for row, column in ((20, 30), (20, 90), (80, 61))]
    moves = _moves(world, cost)
    best, label, before = _spread(moves, cost.size, starts)
    # The way round the lake is longer than those to the third start: that pair is not joined.
    assert set(_links(moves, best, label)) == {(0, 2), (1, 2)}
    assert np.isinf(best.reshape(shape)[:60, 60:64]).all()
    cell = 80 * shape[1] + 90
    while before[cell] >= 0:
        cell = before[cell]
        assert np.isfinite(cost.flat[cell])
    assert cell == starts[2]
    # Without the lake the first two are the closest pair.
    moves = _moves(world, np.ones(shape))
    best, label, _ = _spread(moves, cost.size, starts)
    assert (0, 1) in _links(moves, best, label)


def test_the_way_may_cross_a_wrap_join() -> None:
    cost = np.ones((96, 128))
    starts = [40 * 128 + 5, 40 * 128 + 120]
    totals = {}
    for boundary in ("bounded", "wrap_x"):
        moves = _moves(_world(boundary=boundary), cost)
        best, label, _ = _spread(moves, cost.size, starts)
        totals[boundary] = _links(moves, best, label)[0, 1][0]
    assert totals["bounded"] == pytest.approx(115 * 500)
    assert totals["wrap_x"] == pytest.approx(13 * 500)


def test_overview_export(tmp_path, box_nodes) -> None:
    runner = CliRunner()

    def run(*args: str, ok: bool = True) -> str:
        result = runner.invoke(app, list(args))
        assert (result.exit_code == 0) == ok, result.output
        return result.output

    create = ["--seed", "42", "--geometry", "flat", "--geography", "world"]
    create += ["--width-m", "32000", "--height-m", "32000", "--overview-resolution", "128"]
    exports = []
    for name in ("first", "second"):
        project = tmp_path / name
        run("world-create", "--project", str(project), *create, "--hydrology", "hierarchical")
        output = run("world-overview", "--project", str(project), "--roads")
        assert "major towns: 16 of 16 tiles searched" in output
        folders = project / "overview-roads", project / "major-roads"
        exports.append({p.name: p.read_bytes() for f in folders for p in f.iterdir()})
    assert exports[0] == exports[1]
    files = exports[0]
    assert set(files) == {
        "README.md",
        "heightmap.png",
        "metadata.json",
        "roads.png",
        "roads.json",
        "roads-preview.png",
        "major-roads.json",
    }
    guide = files["README.md"].decode()
    assert "## Major roads" in guide and "Lanes lead" not in guide
    meta = json.loads(files["metadata.json"])
    assert "roads" not in meta["omitted_layers"]
    assert meta["roads"]["legend"] == {"none": 0, "major": 3}
    joined = {end for r in json.loads(files["roads.json"])["roads"] for end in (r["from"], r["to"])}
    assert meta["roads"]["major_tiles_without_a_line"] == 16 - len(joined)

    project = tmp_path / "first"
    run("world-overview", "--project", str(project), "--water", "major")
    major = project / "overview-major"
    assert (major / "heightmap.png").read_bytes() == files["heightmap.png"]
    water = read_png(major / "water.png")[0]
    mask = read_png(project / "overview-roads" / "roads.png")[0]
    assert mask.shape == water.shape and set(np.unique(mask).tolist()) == {0, 3}
    assert not np.isin(water[mask > 0], (1, 2)).any()
    roads = json.loads(files["roads.json"])["roads"]
    assert roads and all(road["class"] == "major" for road in roads)

    run("world-overview", "--project", str(project), "--roads", ok=False)  # never replaced
    for extra in (["--biomes"], ["--water", "major"], ["--settlements"], ["--borders"]):
        run("world-overview", "--project", str(tmp_path / "second"), "--roads", *extra, ok=False)
    dry = tmp_path / "dry"
    run("world-create", "--project", str(dry), *create)
    assert "hydrology" in run("world-overview", "--project", str(dry), "--roads", ok=False)
    assert not (dry / "overview-roads").exists()

    # The stored lines are read back exactly; those of another world or a changed file are refused.
    world = load_project(project).definition
    stored = json.loads(files["major-roads.json"])
    lines = major_roads.stored_major_roads(world, stored)
    assert major_roads.major_roads_record(world, lines) == stored
    with pytest.raises(ValueError, match="world_id"):
        major_roads.stored_major_roads(_world(), stored)
    path = project / "major-roads" / "major-roads.json"
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(ValueError, match="stored major roads .* delete major-roads/ and its entry"):
        project_major_roads(project, world)
    with pytest.raises(ValueError, match="delete major-roads/ and its entry"):  # any other export
        write_coverage(project, load_project(project))
    # What the message says repairs it.
    path.unlink()
    path.parent.rmdir()
    index = json.loads((project / "coverage.json").read_text())
    index["areas"] = [area for area in index["areas"] if area["area_id"] != "major-roads"]
    (project / "coverage.json").write_text(json.dumps(index))
    project_major_roads(project, world)
    assert path.read_bytes() == files["major-roads.json"]


WIDE = sized("flat", 64_000.0, 1)  # 8 x 4 tiles


def follow(places, towns=(), near=lambda place, reach: True):
    """A network whose only major road leads along these places, and one without."""
    geo = _geography(WIDE)
    places = np.array(places, dtype=float)
    tiles = [tuple(tile) for tile in geo.lattice.tiles(places[[0, -1]]).tolist()]
    points = np.stack(geo.base.displacement.positions(places), axis=1)
    major = major_roads.followed(WIDE, [major_roads.MajorLine(*tiles, points)])
    nets = []
    for given in (major, None):
        sites = Sites(geo)
        sites.at = lambda kind, tile: dict(towns).get(tile) if kind is TOWN else None
        nets.append(roads.Network(sites, near, None, given))
    return major, *nets


def test_a_region_follows_the_line_from_tile_to_tile() -> None:
    y = 14_500.0
    major, net, old = follow([(4000.0, y), (36_000.0, y)])
    row = [(0, column, 1) for column in range(5)]
    assert major.pairs == frozenset(zip(row, row[1:], strict=False))
    assert set(major.places) == set(row[1:-1])
    moved = 0
    for tile in row[1:-1]:
        aside = abs(net.node(tile).place[1] - y)
        if aside > 6 * roads.CELL_M:  # it stays where a town may lie, if that is near
            assert aside < roads.NODE_REACH_M + 6 * roads.CELL_M
            assert np.array_equal(net.node(tile).place, old.node(tile).place)
        else:
            moved += 1
    assert moved
    assert all(net.joined(*pair) for pair in major.pairs)
    for tile in (row[0], row[-1]):  # major towns keep their place
        assert np.array_equal(net.node(tile).place, old.node(tile).place)
    # Two rows on nothing changes.
    for a, b in (((0, 1, 3), (0, 2, 3)), ((0, 6, 3), (0, 7, 3)), ((0, 6, 0), (0, 7, 0))):
        assert np.array_equal(net.node(a).place, old.node(a).place)
        assert net.joined(a, b) == old.joined(a, b)


def test_a_line_passes_by_a_tile_that_it_only_clips() -> None:
    corner = 8000.0
    major = follow([(4000.0, 4000.0), (corner - 300, corner + 300), (12_000.0, 12_000.0)])[0]
    assert major.pairs == {((0, 0, 0), (0, 1, 1))} and not major.places
    major = follow([(4000.0, 4000.0), (4000.0, 12_000.0), (12_000.0, 12_000.0)])[0]
    assert major.pairs == {((0, 0, 0), (0, 0, 1)), ((0, 0, 1), (0, 1, 1))}


def test_a_town_beside_the_line_has_a_road_to_it() -> None:
    geo, tile = _geography(WIDE), (0, 2, 1)
    centre = Sites(geo).box_centre(TOWN, tile)
    y = centre[1] + (2500 if centre[1] < 12_000 else -2500)
    town = SimpleNamespace(point=centre, kind=TOWN)

    def near(place, reach):
        return bool(np.linalg.norm(place - centre) < 500 + reach)

    net = follow([(4000.0, y), (36_000.0, y)], {tile: town}, near)[1]
    assert net._gap(net.node(tile).place[None], centre)[0] > 2000 and net._town(tile) is None
    lead = net.lanes(tile)[None]
    assert abs(net._gap(lead.lines[0], centre)[0] - TOWN.radius_m) < 2 * roads.STEP_M
    others = [net.line(*pair, set(pair)) for pair in net.pairs(tile)]
    assert min(net._gap(way, lead.lines[-1][-1]).min() for way in others) < 0.01
    # A line that comes near leads to the town itself.
    net = follow([(4000.0, centre[1] + 500), (36_000.0, centre[1] + 500)], {tile: town}, near)[1]
    assert net._gap(net.node(tile).place[None], centre)[0] <= 6 * roads.CELL_M * 2**0.5
    assert net._town(tile) is town
