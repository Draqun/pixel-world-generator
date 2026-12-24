"""region-export --roads: one network of roads between town tiles, the same in every region."""

import json
import math

import numpy as np
import pytest

from pixel_world import roads
from pixel_world.cli import main
from pixel_world.png import read_png
from pixel_world.regional import Region
from pixel_world.roads import NODE_REACH_M, Network
from pixel_world.settlements import TOWN, Settlement, Sites, _geography
from pixel_world.writer import create_project, write_region
from test_output_readmes import assert_file_table
from test_regional import hashes
from test_settlements import sized
from test_world_terrain_water import make

WORLDS = {
    "flat": sized("flat", 24_000.0, 1),
    "wrap": sized("wrap", 24_000.0, 3),
    "sphere": sized("sphere", 5000.0, 1),  # a tile per cube face
}


def network(world, towns=(), near=True):
    """The roads of a world with only these towns; no water is ever refined for them."""
    sites = Sites(_geography(world))
    sites.at = lambda kind, tile: dict(towns).get(tile)
    return Network(sites, lambda place, reach: near)


def all_tiles(net):
    lattice = net._lattice
    return [
        (face, i, j)
        for face in range(len(lattice.faces))
        for i in range(lattice.columns)
        for j in range(lattice.rows)
    ]


@pytest.fixture(scope="module")
def drawn():
    """Per kind of world its network and the lines of its roads, on a sphere those of one tile."""
    found = {}
    for kind, world in WORLDS.items():
        net = network(world)
        tiles = [(0, 0, 0)] if kind == "sphere" else all_tiles(net)
        pairs = sorted({pair for tile in tiles for pair in net.pairs(tile)})
        lines = {pair: net.line(*pair) for pair in pairs}
        found[kind] = net, {pair: line for pair, line in lines.items() if line is not None}
    return found


def apart(net, points, others):
    """Metres from each point to the nearest of the others."""
    return np.array([net._gap(others, point).min() for point in points])


def flat_metres(net, line):
    """A line in metres of a plane that touches it in its middle."""
    if not net._sphere:
        return net._continuous(line)
    normal = line[len(line) // 2]
    right = np.cross(normal, (0.6, 0.0, 0.8))
    right /= np.linalg.norm(right)
    return np.stack((line @ right, line @ np.cross(normal, right)), axis=1) * net._world.radius_m


@pytest.mark.parametrize("kind", WORLDS)
def test_neighbours_are_mutual_and_go_on_past_joins_and_cube_edges(kind):
    net = network(WORLDS[kind])
    around = {tile: net.neighbours(tile) for tile in all_tiles(net)}
    for tile, others in around.items():
        assert tile not in others.values()
        assert all(tile in around[other].values() for other in others.values())
    counts = {len(set(others.values())) for others in around.values()}
    # Of 3 x 2 tiles: corners and middles of a bounded world, and no ends of a wrapped one.
    assert counts == {"flat": {3, 5}, "wrap": {5}, "sphere": {4}}[kind]
    # Three tiles meet at a corner of the cube, so there one neighbour is missing.
    lattice = network(sized("sphere", 20_000.0, 1))
    assert len(lattice.neighbours((0, 0, 0))) == 7 and len(lattice.neighbours((0, 0, 1))) == 8


def test_cells_past_a_cube_edge_are_those_of_the_next_face():
    net = network(sized("sphere", 10_000.0, 1))
    count = net._lattice.columns
    assert count == 2
    place = (np.arange(5) + 0.5) / 5
    u, v = (t.ravel() for t in np.meshgrid(place, place))
    for face in range(6):
        for tile, step in (((face, count - 1, 0), (1, 0)), ((face, 1, 0), (0, -1))):
            over, real = net._beyond(face, tile[1] + step[0] + u, tile[2] + step[1] + v)
            next_face, i, j = net.neighbours(tile)[step]
            own, _ = net._beyond(next_face, i + u, j + v)
            assert next_face != face and real.all() and apart(net, over, own).max() < 1e-3
    assert not net._beyond(0, np.array([-0.5]), np.array([-0.5]))[1].any()  # past a corner


@pytest.mark.parametrize("kind", WORLDS)
def test_roads_do_not_depend_on_the_order_they_are_asked_for(drawn, kind):
    _, lines = drawn[kind]
    again = network(WORLDS[kind])
    for pair in list(lines)[::-1][:2]:
        assert np.array_equal(again.line(*pair), lines[pair])


@pytest.mark.parametrize("kind", WORLDS)
def test_ways_are_dry_and_reach_both_nodes(drawn, kind):
    net, lines = drawn[kind]
    assert len(lines) >= 2
    if kind == "sphere":
        assert any(a[0] != b[0] for a, b in lines)
    for pair in lines:
        places = net._bent(net.route(*pair))
        _, land, carrier = roads._ground(net._geo, places)
        assert land.all() and not net._geo.fresh._lakes.contain(carrier).any()
        for tile, place in zip(pair, (places[0], places[-1]), strict=True):
            assert net._gap(place[None], net.node(tile).place)[0] < 1e-3


@pytest.mark.parametrize("water", ["sea", "lake"])
def test_no_road_crosses_sea_or_lake(drawn, monkeypatch, water):
    _, lines = drawn["flat"]
    pair = next(pair for pair in lines if pair[0][1] != pair[1][1] and pair[0][2] == pair[1][2])
    net = network(WORLDS["flat"])
    middle = (net.node(pair[0]).place[0] + net.node(pair[1]).place[0]) / 2

    def drowned(points):
        return abs(points[:, 0] - middle) < 400

    if water == "sea":
        ground = roads._ground

        def sea(geo, points):
            height, land, carrier = ground(geo, points)
            return height, land & ~drowned(points), carrier

        monkeypatch.setattr(roads, "_ground", sea)
    else:
        monkeypatch.setattr(net._geo.fresh._lakes, "contain", drowned)
    assert net.line(*pair) is None


@pytest.mark.parametrize("kind", ["flat", "wrap"])
def test_roads_are_joined_curves(drawn, kind):
    net, lines = drawn[kind]
    reach = 9  # points, about 72 m
    for line in lines.values():
        assert net._gap(line[1:], line[:-1]).max() < 2 * roads.STEP_M
        line = flat_metres(net, line)
        before, after = (
            line[reach:-reach] - line[: -2 * reach],
            line[2 * reach :] - line[reach:-reach],
        )
        lengths = np.linalg.norm(before, axis=1) * np.linalg.norm(after, axis=1)
        turn = np.degrees(np.arccos(np.clip((before * after).sum(axis=1) / lengths, -1, 1)))
        assert turn.max() < 80
        for start in range(0, len(line) - 80, 10):  # nowhere straight for 640 m
            part = line[start : start + 80] - line[start]
            chord = part[-1] / np.linalg.norm(part[-1])
            assert abs(part[:, 0] * chord[1] - part[:, 1] * chord[0]).max() > 2


def test_roads_that_share_ground_are_one_line(drawn):
    net, lines = drawn["flat"]
    shared = 0
    for pair, line in lines.items():
        for other in (o for p, o in lines.items() if p != pair and set(p) & set(pair)):
            gaps = apart(net, line, other)
            shared = max(shared, int((gaps < 0.01).sum()))
            beside = np.concatenate(([0], (gaps > 5) & (gaps < 40), [0])).astype(int)
            starts, ends = (np.flatnonzero(np.diff(beside) == side) for side in (1, -1))
            assert (ends - starts).max(initial=0) * roads.STEP_M < 300
    assert shared * roads.STEP_M > 100


def test_roads_cross_the_wrap_join(drawn):
    net, lines = drawn["wrap"]
    jumps = [abs(np.diff(line[:, 0])).max() > net._world.width_m / 2 for line in lines.values()]
    assert any(jumps) and not all(jumps)


@pytest.mark.parametrize("kind", ["flat", "sphere"])
def test_what_happens_at_a_node_shows_only_near_it(drawn, kind):
    net, lines = drawn[kind]
    far = network(WORLDS[kind], near=False)
    for (a, b), line in list(lines.items())[:2]:
        plain = far.line(a, b)
        for one, other in ((line, plain), (plain, line)):
            away = np.min([net._gap(one, net.node(tile).place) for tile in (a, b)], axis=0)
            assert apart(net, one[away > NODE_REACH_M], other).max(initial=0) < 1e-6


@pytest.mark.parametrize("kind", ["flat", "sphere"])
def test_roads_end_at_the_footprint_of_a_town(drawn, kind):
    net, lines = drawn[kind]
    tile = max((t for pair in lines for t in pair), key=lambda t: sum(t in pair for pair in lines))
    place = net._grid(tile, *(range(c + 3, c + 5) for c in net.node(tile).cell))[1][0]
    town = Settlement(TOWN, "", False, place, 0.0, 0.0, False, 128.0)
    served = network(WORLDS[kind], {tile: town})
    for pair in [pair for pair in lines if tile in pair][:2]:
        line = served.line(*pair)
        gaps = served._gap(line, place)
        end = gaps[0] if pair[0] == tile else gaps[-1]
        assert TOWN.radius_m - 2 * roads.STEP_M < end == gaps.min() <= TOWN.radius_m


def beside(net, place, width=150, height=120, dx=0, dy=0):
    """A region whose middle lies dx, dy metres from a real place."""
    first, second = (float(v[0]) for v in net._base.displacement.positions(place[None]))
    x, y = dx - width // 2, dy - height // 2
    if net._sphere:
        return Region(x, y, width, height, first, second)
    return Region(x + math.floor(first), y + math.floor(second), width, height)


def export(path, world, region, **options):
    if not path.exists():
        create_project(path, world)
    return write_region(path, world, region, settlements=True, **{"roads": True} | options)


def test_roads_left_out_early_would_not_show(monkeypatch):
    sites = Sites(_geography(WORLDS["flat"]))
    sites.at = lambda kind, tile: None
    dry, blank = np.zeros((200, 300), dtype=np.uint8), np.zeros((200, 300, 3), dtype=np.uint8)
    asked = []
    line = Network.line
    monkeypatch.setattr(Network, "line", lambda net, a, b: asked.append(a) or line(net, a, b))

    def found():
        region = Region(7850, 7900, 300, 200)  # where four tiles meet
        records, mask, _ = roads.region_roads(WORLDS["flat"], region, sites, dry, blank)
        return records, mask.tobytes()

    some = found()
    few = len(asked)
    monkeypatch.setattr(Network, "may_show", lambda *_: True)
    assert found() == some and few < len(asked) - few


def listed(directory):
    return json.loads((directory / "roads.json").read_bytes())["roads"]


@pytest.mark.parametrize("kind", ["wrap", "sphere"])
def test_overlapping_regions_agree_in_either_order(tmp_path, drawn, kind):
    net, lines = drawn[kind]
    world = WORLDS[kind]
    crosses = (
        [line for (a, b), line in lines.items() if a[0] != b[0]]
        if kind == "sphere"
        else [line for line in lines.values() if abs(np.diff(line[:, 0])).max() > 1000]
    )
    line = crosses[0]  # over the join or a cube edge
    middle, aside = (beside(net, line[len(line) // 2], **by) for by in ({}, {"dx": 40, "dy": 30}))
    first = [export(tmp_path / "a", world, region) for region in (middle, aside)]
    _geography.cache_clear()
    assert hashes(export(tmp_path / "b", world, aside)) == hashes(first[1])  # asked for first
    whole, part = (read_png(d / "roads.png")[0] for d in first)
    dx, dy = aside.x_m - middle.x_m, aside.y_m - middle.y_m
    assert (part == 2).any() and np.array_equal(whole[dy:, dx:], part[:-dy, :-dx])


def test_the_switch_adds_layers_and_changes_no_other(tmp_path, drawn):
    net, lines = drawn["flat"]
    world = WORLDS["flat"]
    pair, line = next(iter(lines.items()))
    region = beside(net, line[len(line) // 2])
    plain = export(tmp_path / "w", world, region, roads=False)
    before = hashes(plain)
    added = export(tmp_path / "w", world, region)
    after = hashes(added)
    assert added != plain and hashes(plain) == before
    assert set(after) - set(before) == {"roads.json", "roads.png", "roads-preview.png"}
    for name in set(before) - {"metadata.json", "README.md"}:
        assert after[name] == before[name], name
    meta, original = (json.loads((d / "metadata.json").read_bytes()) for d in (added, plain))
    assert meta.pop("roads")["legend"] == {"none": 0, "road": 2}
    omitted = [name for name in original.pop("omitted_layers") if name != "roads"]
    assert meta.pop("omitted_layers") == omitted and meta == original
    guide, old = assert_file_table(added), assert_file_table(plain)
    assert "roads.png labels: 0 = none, 2 = road" in guide and "roads.png" not in old

    mask, water = (read_png(added / name)[0] for name in ("roads.png", "water.png"))
    assert set(np.unique(mask)) == {0, 2} and not mask[water != 0].any()
    records = listed(added)
    names = ["flat:{1}:{2}".format(*tile) for tile in pair]
    record = next(r for r in records if r["id"] == "road:" + "/".join(names))
    assert (record["class"], record["from"], record["to"]) == ("road", *names)
    # The mask holds what lies within half a road width of the listed lines, water apart.
    rows, columns = np.indices(mask.shape) + 0.5
    near = np.zeros(mask.shape, dtype=bool)
    for x, y in (p for r in records for part in r["lines"] for p in part):
        near |= np.hypot(columns - x, rows - y) < roads.ROAD_WIDTH_M / 2 - 0.01
    assert near.any() and mask[near & (water == 0)].all()
    assert mask.astype(bool).sum() < 12 * max(mask.shape) * len(records)


def test_roads_need_settlements(capsys, tmp_path):
    path = tmp_path / "world"
    create_project(path, make("flat"))
    before = hashes(path)
    args = ["region-export", "--project", str(path), "--x", "0", "--y", "0", "--roads"]
    with pytest.raises(SystemExit):
        main(args)
    assert "--settlements" in capsys.readouterr().err
    assert hashes(path) == before and not (path / "regions").exists()


def test_command_exports_roads_of_a_world_without_neighbours(capsys, tmp_path):
    path = tmp_path / "world"
    create_project(path, make("flat"))  # one tile
    args = ["region-export", "--project", str(path), "--x", "0", "--y", "0", "--settlements"]
    assert main([*args, "--roads", "--width", "16", "--height", "16"]) == 0
    directory = json.loads(capsys.readouterr().out)["directory"]
    assert read_png(f"{directory}/roads.png")[0].shape == (16, 16)
    assert json.loads(open(f"{directory}/roads.json").read())["roads"] == []
