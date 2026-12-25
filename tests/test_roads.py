"""region-export --roads: one network of roads between town tiles, the same in every region."""

import json
import math
from types import SimpleNamespace

import numpy as np
import pytest

from pixel_world import road_water, roads
from pixel_world.cli import main
from pixel_world.conditioning import _closest
from pixel_world.png import read_png
from pixel_world.regional import Region
from pixel_world.roads import NODE_REACH_M, Network
from pixel_world.settlements import TOWN, VILLAGE, Settlement, Sites, _geography
from pixel_world.world import HydrologyDefinition, WorldDefinition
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


def network(world, towns=()):
    """The roads of a world with only these towns; no water is ever refined for them."""
    sites = Sites(_geography(world))
    sites.at = lambda kind, tile: dict(towns).get(tile)
    return Network(sites, lambda place, reach: True)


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
        lines = {pair: net.line(*pair, set(pair)) for pair in pairs}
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
        assert np.array_equal(again.line(*pair, set(pair)), lines[pair])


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
    assert net.line(*pair, set(pair)) is None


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
    far = network(WORLDS[kind])
    for (a, b), line in list(lines.items())[:2]:
        plain = far.line(a, b, set())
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
        line = served.line(*pair, set(pair))
        gaps = served._gap(line, place)
        end = gaps[0] if pair[0] == tile else gaps[-1]
        assert TOWN.radius_m - 2 * roads.STEP_M < end == gaps.min() <= TOWN.radius_m


def served_by_lanes(monkeypatch, near, town=None):
    """The flat world with a village in the middle of every box and no fine water."""
    monkeypatch.setattr(road_water.RoadWater, "stretches", lambda *_: [])
    sites = Sites(_geography(WORLDS["flat"]))

    def village(kind, tile):
        if kind is VILLAGE:
            place = sites.box_centre(VILLAGE, tile)
        else:
            place = town if tile == (0, 0, 1) else None
        return place if place is None else Settlement(kind, "", False, place, 0, 0, False, 128.0)

    sites.at = village
    return Network(sites, near)


@pytest.mark.parametrize("served", [False, True])
def test_lanes_lead_from_villages_into_roads_or_to_the_town(monkeypatch, served):
    town = network(WORLDS["flat"]).node((0, 0, 1)).place if served else None
    net = served_by_lanes(monkeypatch, lambda place, reach: True, town)
    lanes = net.lanes((0, 0, 1))
    assert len(lanes) == 6
    ways = [np.concatenate(net.road(*pair).lines) for pair in net.pairs((0, 0, 1))]
    joined = 0
    for home, lane in lanes.items():
        village = net._sites.at(VILLAGE, home).point
        line = flat_metres(net, np.concatenate(lane.lines))
        assert abs(net._gap(lane.lines[0], village)[0] - VILLAGE.radius_m) < 2 * roads.STEP_M
        others = [np.concatenate(o.lines) for h, o in lanes.items() if h != home]
        end = lane.lines[-1][-1]
        assert len(lane.lines) == 1  # does not leave a way that it has joined
        edge = np.inf
        if served:
            edge = net._gap(lane.lines[0], town).min() - TOWN.radius_m
            assert edge > -2 * roads.STEP_M  # never through the town
        assert min(net._gap(way, end).min() for way in ways + others) < 0.01 or edge < 0.01
        joined += min(net._gap(way, end).min() for way in ways) < 0.01 or edge < 0.01
        for way in ways + others:  # never side by side
            gaps = apart(net, np.concatenate(lane.lines), way)
            beside = np.concatenate(([0], (gaps > 1) & (gaps < 15), [0])).astype(int)
            starts, ends = (np.flatnonzero(np.diff(beside) == side) for side in (1, -1))
            assert (ends - starts).max(initial=0) <= 2 * roads.BLEND
        step = line[3:] - line[:-3]
        step /= np.linalg.norm(step, axis=1)[:, None]
        assert (step[3:] * step[:-3]).sum(axis=1).min(initial=1) > 0.3  # nor a corner at its end
    assert joined >= 2


def test_a_lane_goes_round_water_that_cuts_it_off_near_the_node(monkeypatch):
    net = served_by_lanes(monkeypatch, lambda place, reach: True)
    tile, home = (0, 0, 1), (0, 0, 7)
    node = net.node(tile).place
    paths = [np.concatenate(net.road(*pair).lines) for pair in net.pairs(tile)]
    # A strait beside the node, longer than the ground on which a lane looks for the real roads.
    side = np.sign(np.mean([path.mean(axis=0) for path in paths], axis=0)[0] - node[0])

    def drowned(points):
        away = -side * (points[:, 0] - node[0])
        return (away > 300) & (away < 700) & (abs(points[:, 1] - node[1]) < 1800)

    ground = roads._ground

    def sea(geo, points):
        height, land, carrier = ground(geo, points)
        return height, land & ~drowned(points), carrier

    monkeypatch.setattr(roads, "_ground", sea)
    net = served_by_lanes(monkeypatch, lambda place, reach: True)
    village = node - side * np.array((1000.0, 0.0))
    monkeypatch.setattr(
        net._sites,
        "box_centre",
        lambda kind, at: village if kind is VILLAGE and at == home else None,
    )
    lane = net.lanes(tile)[home]
    ways = [np.concatenate(net.road(*pair).lines) for pair in net.pairs(tile)]
    line = np.concatenate(lane.lines)
    assert min(net._gap(way, line[-1]).min() for way in ways) < 0.01 and not drowned(line).any()


def test_a_lane_that_water_keeps_from_the_road_on_one_side_takes_the_other(monkeypatch):
    net = served_by_lanes(monkeypatch, lambda place, reach: True)
    tile = (0, 0, 1)
    ways = [np.concatenate(net.road(*pair).lines) for pair in net.pairs(tile)]
    found = 0
    for home, lane in net.lanes(tile).items():
        end = lane.lines[-1][-1]
        way = min(ways, key=lambda way: net._gap(way, end).min())
        at = int(net._gap(way, end).argmin())
        if net._gap(way, end).min() > 0.01 or not 40 < at < len(way) - 40:
            continue
        # A pool on the road just behind the junction, on the side to which the lane turns.
        ahead = 1 if (way[at + 4] - way[at - 4]) @ (end - lane.lines[-1][-12]) > 0 else -1
        pool = way[at + 6 * ahead]

        def stretches(water, line, pool=pool):
            wet = np.flatnonzero(net._gap(line, pool) < 30)
            return [(int(wet[0]), int(wet[-1]))] if wet.size else []

        flooded = served_by_lanes(monkeypatch, lambda place, reach: True)
        monkeypatch.setattr(road_water.RoadWater, "stretches", stretches)
        monkeypatch.setattr(road_water.RoadWater, "led", lambda *_: None)
        other = flooded.lanes(tile)[home]
        roads_now = [np.concatenate(flooded.road(*pair).lines) for pair in flooded.pairs(tile)]
        assert not other.gaps
        assert min(net._gap(way, other.lines[-1][-1]).min() for way in roads_now) < 0.01
        found += 1
    assert found


def test_a_village_joins_a_road_that_it_reaches_before_its_way(monkeypatch):
    net = served_by_lanes(monkeypatch, lambda place, reach: True)
    tile, home = (0, 0, 1), (0, 0, 7)
    path = np.concatenate(net.road(*net.pairs(tile)[0]).lines)
    beside = path[abs(net._gap(path, net.node(tile).place) - 2500).argmin()] + (150.0, 0.0)
    centre = net._sites.box_centre(VILLAGE, next(iter(net.lanes(tile))))
    monkeypatch.setattr(
        net._sites,
        "box_centre",
        lambda kind, at: centre if kind is VILLAGE and at == home else None,
    )
    site = Settlement(VILLAGE, "", False, beside, 0, 0, False, 128.0)
    monkeypatch.setattr(net._sites, "at", lambda kind, at: site if kind is VILLAGE else None)
    lane = np.concatenate(net.lanes(tile)[home].lines)
    assert np.linalg.norm(np.diff(lane, axis=0), axis=1).sum() < 400
    assert net._gap(path, lane[-1]).min() < 0.01


def test_a_way_that_meets_an_earlier_one_goes_on_as_that_does():
    earlier = {}
    assert roads._joined([1, 2, 3, 4], earlier) == [1, 2, 3, 4]
    assert roads._joined([3, 9, 8], earlier) == [1, 2, 3, 9, 8]
    assert roads._joined([9, 7], earlier) == [1, 2, 3, 9, 7]
    assert roads._joined([], earlier) == []


def test_a_lane_is_the_same_wherever_a_region_lies(monkeypatch):
    net = served_by_lanes(monkeypatch, lambda place, reach: True)
    lanes = net.lanes((0, 0, 1))
    for home, lane in list(lanes.items())[::3]:
        for spot in (lane.lines[0][0], lane.lines[-1][-1]):
            part = served_by_lanes(
                monkeypatch,
                lambda place, reach, at=spot: net._gap(at[None], place)[0] <= reach + 200,
            ).lanes((0, 0, 1))
            for name in lanes:
                whole, seen = (
                    np.concatenate(found[name].lines) if name in found else np.empty((0, 2))
                    for found in (lanes, part)
                )
                whole, seen = (p[net._gap(p, spot) < 200] if len(p) else p for p in (whole, seen))
                assert np.array_equal(whole, seen), (home, name)


class Fake:
    """Water made of round lakes and of rivers along real lines, on a flat world."""

    step_m = 3  # between the saved points of a river

    def __init__(self, net, lakes, rivers, joins):
        self.lakes, self.courses, self.rivers = lakes, rivers, []
        self.joins = np.array(joins, dtype=float).reshape(-1, 2)
        for line, widths in rivers:
            count = len(line) - 1
            at = np.arange(
                0, count + 1e-9, self.step_m * count / np.linalg.norm(line[-1] - line[0])
            )
            dense = np.stack([np.interp(at, np.arange(count + 1), axis) for axis in line.T])
            feature = SimpleNamespace(feature_id="river", width_m=float(max(widths)))
            self.rivers.append((feature, net._base.displacement.carrier(*dense)))
        self.sources = {"river": rivers[0][0][[0, 1]]} if rivers else {}

    def at(self, points):
        found = np.zeros(len(points), dtype=np.uint8)
        for line, widths in self.courses:
            for a, b, width in zip(line, line[1:], widths, strict=False):
                gaps = _closest(points, a[None], b[None], None)[0]
                found[gaps <= width / 2] = 3
        for place, radius in self.lakes:
            found[np.linalg.norm(points - place, axis=1) <= radius] = 2
        return found


START = np.array((11_000.0, 4_000.0))  # dry land, no backbone water


def led(monkeypatch, **water):
    """A gently bent road eastwards over 1 km, led over some made-up water around its middle."""
    net = network(WORLDS["flat"])
    x = np.arange(0, 1000, 8.0)
    line = START + np.stack((x, 20 * np.sin(x / 150) + water.get("south", 0)), axis=1)
    line = START + water["line"] if "line" in water else line
    shifted = {
        "lakes": [(START + place, radius) for place, radius in water.get("lakes", ())],
        "rivers": [
            (START + np.array(course), widths) for course, widths in water.get("rivers", ())
        ],
        "joins": [START + place for place in water.get("joins", ())],
    }
    fake = Fake(net, **shifted)
    monkeypatch.setattr(net._water, "water", lambda points: fake)
    monkeypatch.setattr(net, "route", lambda a, b: line)
    monkeypatch.setattr(net, "line", lambda a, b, right: line)
    monkeypatch.setattr(net, "node", lambda tile: SimpleNamespace(place=START - 9000))
    if "region" in water:
        x, y = (START[k] + water["region"][k] + np.linspace(0, 100, 9) for k in (0, 1))
        own = np.stack(np.meshgrid(x, y), axis=-1).reshape(-1, 2)
        net._near = lambda place, reach: net._gap(own, place).min() <= reach + 8
    road = net.road((0, 0, 0), (0, 1, 0))
    if "region" in water:
        return road
    for part in road.lines:
        track = part[:-1, None] + np.linspace(0, 1, 9)[:, None] * np.diff(part, axis=0)[:, None]
        track = track.reshape(-1, 2)
        over = [np.linalg.norm(track - d.centre, axis=1) <= d.length_m / 2 for d in road.decks]
        wet = fake.at(track[~np.any([*over, np.zeros(len(track), bool)], axis=0)])
        assert np.count_nonzero(wet) <= water.get("wet", 0)
        if len(part) > 20:  # no kinks, also where the new way begins
            step = np.diff(part[::3], axis=0)
            step /= np.linalg.norm(step, axis=1)[:, None]
            assert (step[1:] * step[:-1]).sum(axis=1).min() > 0.5
        assert not crosses_itself(part)
    for deck in road.decks:
        assert deck.length_m <= road_water.DECK_M and not fake.at(deck.ends).any()
    assert np.linalg.norm(road.lines[0][0] - line[0]) <= water.get("shorter", 0)
    assert np.array_equal(road.lines[-1][-1], line[-1])
    return road


def crosses_itself(line):
    a, b = line[:-1], line[1:]

    def side(p, q, r):  # of every piece, for the ends of every other
        return np.sign((q - p)[..., 0] * (r - p)[..., 1] - (q - p)[..., 1] * (r - p)[..., 0])

    c, d = a[:, None], b[:, None]
    met = (side(a, b, c) * side(a, b, d) < 0) & (side(c, d, a) * side(c, d, b) < 0)
    return np.triu(met, 2).any()


def course(x0, y0, x1, y1):
    return np.linspace((x0, y0), (x1, y1), 21)


@pytest.mark.parametrize("width, ford", [(8.0, False), (2.0, True)])
def test_a_river_is_crossed_square_to_its_course(monkeypatch, width, ford):
    river = course(300, -500, 700, 500)  # the road meets it at about 68 degrees
    road = led(monkeypatch, rivers=[(river, np.full(20, width))])
    (deck,) = road.decks
    along = (river[-1] - river[0]) / np.linalg.norm(river[-1] - river[0])
    over = (deck.ends[1] - deck.ends[0]) / np.linalg.norm(deck.ends[1] - deck.ends[0])
    assert abs(along @ over) < 0.1 and deck.ford == ford and len(road.lines) == 1
    assert deck.length_m == pytest.approx(width + 2 * road_water.BANK_M, abs=1.5)


def test_the_widest_river_has_a_bridge(monkeypatch):
    road = led(monkeypatch, rivers=[(course(500, -500, 500, 500), np.full(20, 90.0))])
    (deck,) = road.decks
    assert 94 < deck.length_m <= 100 and not deck.ford and road.gaps == []


def test_a_road_fords_a_brook_below_its_source(monkeypatch):
    monkeypatch.setattr(road_water, "SLOPE_DEG", 60.0)  # where level ground makes ways cheap
    monkeypatch.setattr(roads, "WANDER_M", {600.0: 0.0, 230.0: 0.0})
    brook = [(course(500, -20, 500, 500), np.full(20, 2.0))]
    (deck,) = led(monkeypatch, rivers=brook).decks
    assert deck.ford and abs(deck.centre - START - (500, 0)).max() < 50
    monkeypatch.undo()
    # A source above the road is no reason to come down to the brook.
    assert led(monkeypatch, rivers=[(course(500, 60, 500, 500), np.full(20, 2.0))]).decks == []


def test_no_road_takes_a_long_way_to_keep_from_a_source(monkeypatch):
    """Where no ford fits near by, the short way round the source is the best."""
    monkeypatch.setattr(road_water, "SLOPE_DEG", 60.0)
    monkeypatch.setattr(roads.Network, "_wandering", lambda net, places: np.full(len(places), 0.25))
    joins = [(500, y) for y in range(-20, 501, 30)]
    road = led(monkeypatch, rivers=[(course(500, -20, 500, 500), np.full(20, 2.0))], joins=joins)
    length = sum(np.linalg.norm(np.diff(line, axis=0), axis=1).sum() for line in road.lines)
    assert road.decks == road.gaps == [] and length < 1010


@pytest.mark.parametrize("lakes", [[], [((270, 20 * np.sin(1.8) - 22), 20)]])
@pytest.mark.parametrize("slope", [0.4, -0.4])
def test_a_road_that_goes_back_to_a_ford_makes_no_loop(monkeypatch, slope, lakes):
    """The only ford is 120 m behind the place where the road meets the brook, and also there the
    road can be led round a lake."""
    x = np.linspace(-450, 450, 37)
    brook = np.stack((500 + x, slope * x), axis=1)
    road = led(
        monkeypatch,
        rivers=[(brook, np.full(36, 2.0))],
        joins=brook[abs(x + 120) > 32],
        lakes=lakes,
    )
    length = sum(np.linalg.norm(np.diff(line, axis=0), axis=1).sum() for line in road.lines)
    assert len(road.decks) == 1 and road.gaps == [] and length < 1060


def test_a_road_that_begins_at_a_brook_is_not_lost(monkeypatch):
    """There is no room for a ford before a lake, so the road begins behind the brook."""
    rivers = [(course(3, -500, 3, 500), np.full(20, 2.0))]
    road = led(monkeypatch, rivers=rivers, lakes=[((-36, 0), 20)], shorter=12)
    assert road.gaps == [] and road.decks == []


def test_a_region_at_a_long_way_round_shows_it(monkeypatch):
    """Slantwise over 1.4 km a road is led round a lake to 530 m from where it ran first."""
    t = np.linspace(-450, 1450, 336)
    water = dict(line=np.stack((t, t), axis=1), lakes=[((500, 500), 515)])
    whole = led(monkeypatch, **water).lines[0]
    far = np.abs((whole - START) @ (1, -1)) / np.sqrt(2)
    top = whole[far.argmax()] - START
    assert far.max() > 515
    away = np.sign(top - 500)
    place = top + away * 10 - np.where(away < 0, 100, 0)  # touched by the road at a corner
    place -= away * 20
    monkeypatch.undo()
    part = led(monkeypatch, region=place, **water)
    shown = np.all((whole >= START + place) & (whole <= START + place + 100), axis=1)
    assert shown.any() and part is not None
    assert max(np.linalg.norm(part.lines[0] - p, axis=1).min() for p in whole[shown]) < 0.01


def test_the_wet_stretch_beside_a_loop_is_known_whole(monkeypatch):
    """A road runs along a brook for 1.6 km up to where it meets another."""
    x = np.arange(-1600, 1000, 8.0)
    line = np.stack((x, 20 * np.sin(x / 150)), axis=1)
    at = np.linspace(-450, 450, 37)
    brook = np.stack((500 + at, -0.4 * at), axis=1)
    rivers = [(line[(x > -1400) & (x < 250)][::6], np.full(40, 2.0)), (brook, np.full(36, 2.0))]
    found, once = [], road_water.RoadWater.led

    def spy(self, line, wet):
        found.append((self.stretches(line), once(self, line, wet)))
        return found[-1][1]

    monkeypatch.setattr(road_water.RoadWater, "led", spy)
    joins = brook[abs(at + 180) > 32]
    led(monkeypatch, region=(450, -50), line=line, rivers=rivers, joins=joins)
    named = [(known, way[3]) for known, way in found if way and way[3]]
    assert named and all(k in known for known, names in named for k in names)


def test_a_source_is_found_in_the_water_of_a_world():
    """The brook of this place is said to come from a lake that lies 480 m from its start."""
    world = WorldDefinition(
        seed=7,
        geometry="flat",
        geography="world",
        width_m=256_000,
        height_m=256_000,
        hydrology=HydrologyDefinition(model="hierarchical-v1"),
    )
    sites = Sites(_geography(world))
    place = np.array((200_626.0, 156_187.0))
    net = Network(sites, lambda at, reach: np.linalg.norm(at - place) < reach + 60)
    decks = net.road((0, 24, 19), (0, 25, 19)).decks
    assert any(deck.ford and net._gap(deck.centre[None], place)[0] < 60 for deck in decks)


def test_places_to_cross_do_not_depend_on_how_a_river_is_saved_or_seen():
    net = network(WORLDS["flat"])
    x = np.arange(0, 1500, 2.0)  # saved every 2 m
    saved = START + np.stack((x, 40 * np.sin(x / 90)), axis=1)
    ends = saved[:-10:10], saved[10::10]
    river = SimpleNamespace(feature_id="river", width_m=2.0)
    water = SimpleNamespace(
        rivers=[(river, net._base.displacement.carrier(*saved.T))],
        joins=np.empty((0, 2)),
        at=lambda points: 3 * (_closest(points[:, None], *ends, None)[0].min(axis=1) <= 1),
    )
    grid = np.stack(np.meshgrid(*[np.arange(-200, 200, 8.0)] * 2), axis=-1).reshape(-1, 2)
    seen = []
    for centre in START + ((600, 0), (700, 20)):
        carrier = net._base.displacement.carrier(*(grid + centre).T)
        places = net._water._places(water, carrier, centre, grid)
        seen.append({tuple(np.round(p[0] + centre, 3)): p[3] for p in places})
    one, two = ({at: v for at, v in s.items() if 520 < at[0] - START[0] < 780} for s in seen)
    assert one == two and 0 in one.values() and road_water.UNUSUAL_COST in one.values()
    assert 260 / road_water.STATION_M < len(one) < 2.5 * 260 / road_water.STATION_M


def test_places_to_cross_lie_close_on_stretched_land():
    """The land stretches a river between its saved points; a wide gap would let a road through."""
    net = network(WORLDS["flat"])
    moved = net._base.displacement

    def ground(start):
        saved = np.array(start, dtype=float) + ((0, 0), (0, 500))
        return saved, moved.real(saved[0] + np.linspace(0, 1, 251)[:, None] * (0, 500), 0.01)

    def length(course):
        return np.linalg.norm(np.diff(course, axis=0), axis=1).sum()

    starts = [(x, y) for x in range(2000, 22_000, 2000) for y in range(2000, 14_000, 3000)]
    saved, course = max((ground(start) for start in starts), key=lambda pair: length(pair[1]))
    assert length(course) > 700
    x, y = (
        np.arange(a - 60, b + 60, 8.0) for a, b in zip(course.min(0), course.max(0), strict=True)
    )
    centre = course[0]
    local = np.stack(np.meshgrid(x, y), axis=-1).reshape(-1, 2) - centre
    river = SimpleNamespace(feature_id="river", width_m=2.0)
    water = SimpleNamespace(
        rivers=[(river, saved)],
        joins=np.empty((0, 2)),
        at=lambda points: np.zeros(len(points), dtype=np.uint8),
    )
    places = net._water._places(water, moved.carrier(*(local + centre).T), centre, local)
    middles = np.array([place[0] for place in places])
    assert np.linalg.norm(np.diff(middles, axis=0), axis=1).max() < 1.3 * road_water.STATION_M


def test_a_river_is_divided_inside_the_world_at_a_wrap_join():
    """Past the join the bending has no inverse: the places to cross would be nowhere."""
    net = network(WORLDS["wrap"])
    width = WORLDS["wrap"].width_m
    for saved in ([[300.0, 7000], [width - 300, 7000]], [[width - 300, 7000], [300.0, 7100]]):
        saved = np.array(saved)
        line, _ = net._water._divided(saved, net._gap(saved[:-1], saved[1:]))
        assert (line[:, 0] >= 0).all() and (line[:, 0] < width).all()
        assert (
            net._gap(line[1:], line[:-1]).max() <= road_water.STATION_M + 1e-6 and len(line) > 100
        )


def test_what_is_led_over_a_wrap_join_lies_inside_the_world():
    net = network(WORLDS["wrap"])
    width = WORLDS["wrap"].width_m
    placed = net._water._placed(np.array([[-5.0, 1], [30, 2]]), np.array([width - 10, 7000]))
    assert np.allclose(placed, [[width - 15, 7001], [20, 7002]])
    # And its water is asked for near the join, not all round the world.
    (window,) = net._water._windows(placed)
    assert (window.x_max - window.x_min) / net._base.mesh.layout.columns < 0.05


def test_a_bridge_takes_a_narrow_place_near_by(monkeypatch):
    widths = np.full(20, 24.0)
    widths[10:12] = 6.0  # 20 to 120 m south of the road
    road = led(monkeypatch, rivers=[(course(500, -480, 500, 520), widths)])
    (deck,) = road.decks
    assert deck.length_m < 16 and 20 < deck.centre[1] - START[1] < 120


def test_roads_near_each_other_share_a_ford_or_have_two_apart(monkeypatch):
    monkeypatch.setattr(Fake, "step_m", 25)
    river = (course(480, -500, 520, 500), np.full(20, 2.0))
    decks = [led(monkeypatch, rivers=[river], south=y).decks[0].centre for y in range(0, 41, 4)]
    gaps = np.linalg.norm(np.diff(decks, axis=0), axis=1)
    assert ((gaps < 0.01) | (gaps > 10)).all() and (gaps < 0.01).sum() > 3


def test_a_road_crosses_two_brooks_side_by_side_where_there_is_room(monkeypatch):
    """Straight on from a ford it must not run through the next brook, which `led` checks."""
    along = np.array([(700, -400), (514, -100), (514, 100), (700, 400)])
    rivers = [(course(500, -500, 500, 500), np.full(20, 2.0)), (along, np.full(3, 2.0))]
    road = led(monkeypatch, rivers=rivers)
    assert len(road.decks) == 2 and road.gaps == []

    monkeypatch.undo()  # nowhere room for two fords
    rivers[1] = (course(514, -500, 514, 500), np.full(20, 2.0))
    road = led(monkeypatch, rivers=rivers, wet=8)
    assert len(road.decks) == 1 and road.gaps == []


def test_a_road_keeps_to_one_bank_and_clear_of_joins(monkeypatch):
    x = np.linspace(-200, 1200, 71)
    bend = np.stack((x, 90 - 110 * np.exp(-(((x - 500) / 60) ** 2))), axis=1)
    assert led(monkeypatch, rivers=[(bend, np.full(70, 6.0))]).decks == []

    monkeypatch.undo()
    rivers = [
        (course(500, -500, 500, 500), np.full(20, 6.0)),
        (course(500, 0, 900, 400), np.full(20, 4.0)),
    ]
    assert led(monkeypatch, rivers=rivers, joins=[(500, 0)]).decks

    monkeypatch.undo()
    (deck,) = led(monkeypatch, rivers=rivers[:1], joins=[(500, 0)]).decks
    assert 20 < np.linalg.norm(deck.centre - START - (500, 0)) < 60


def test_no_deck_leads_over_a_lake_in_a_river(monkeypatch):
    lakes = [((500, y), 15) for y in range(-150, 151, 10)]
    river = (course(500, -500, 500, 500), np.full(20, 6.0))
    (deck,) = led(monkeypatch, lakes=lakes, rivers=[river]).decks
    assert abs(deck.centre[1] - START[1]) > 165 and deck.length_m < 16


def test_a_road_keeps_four_metres_from_water(monkeypatch):
    place, radius = np.array((500, 60)), 61
    road = led(monkeypatch, lakes=[(place, radius)])
    before, after = (
        np.linalg.norm(line - START - place, axis=1).min() - radius
        for line in (road.before, np.concatenate(road.lines))
    )
    assert 0 < before < 4 <= after


def test_a_road_goes_round_a_lake_or_has_a_gap(monkeypatch):
    road = led(monkeypatch, lakes=[((500, 10), 90)])
    assert road.decks == road.gaps == [] and len(road.lines) == 1
    monkeypatch.undo()
    wall = [((500, y), 60) for y in range(-900, 901, 50)]
    road = led(monkeypatch, lakes=wall)
    assert len(road.lines) == 2 and len(road.gaps) == 1 and road.decks == []
    assert abs(road.gaps[0] - START - (500, 0)).max() < 30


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
    monkeypatch.setattr(Network, "line", lambda net, *at: asked.append(at) or line(net, *at))

    def found():
        region = Region(15_800, 300, 300, 200)
        records, mask, _ = roads.region_roads(WORLDS["flat"], region, sites, dry, dry, blank)
        return records, mask.tobytes()

    some = found()
    few = len(asked)
    monkeypatch.setattr(Network, "may_show", lambda *_: True)
    assert found() == some and few < len(asked) - few  # some roads were not drawn at all


def listed(directory):
    return json.loads((directory / "roads.json").read_bytes())["roads"]


@pytest.mark.parametrize("kind", ["flat", "wrap", "sphere"])
def test_overlapping_regions_agree_in_either_order(tmp_path, drawn, kind):
    net, lines = drawn[kind]
    world = WORLDS[kind]
    if kind == "flat":  # at a crossing far from the nodes, where a town could change the road
        place = max(
            (deck.centre for deck in net.road(*list(lines)[0]).decks),
            key=lambda at: min(
                net._gap(at[None], net.node(tile).place)[0] for tile in list(lines)[0]
            ),
        )
    else:  # over the join or a cube edge
        line = next(
            line
            for (a, b), line in lines.items()
            if (a[0] != b[0] if kind == "sphere" else abs(np.diff(line[:, 0])).max() > 1000)
        )
        place = line[len(line) // 2]
    middle, aside = (beside(net, place, **by) for by in ({}, {"dx": 40, "dy": 30}))
    first = [export(tmp_path / "a", world, region) for region in (middle, aside)]
    if kind == "wrap":  # asked for first
        _geography.cache_clear()
        assert hashes(export(tmp_path / "b", world, aside)) == hashes(first[1])
    whole, part = (read_png(d / "roads.png")[0] for d in first)
    dx, dy = aside.x_m - middle.x_m, aside.y_m - middle.y_m
    assert np.isin(part, (2, 3)).any() and np.array_equal(whole[dy:, dx:], part[:-dy, :-dx])
    if kind == "flat":  # every tile of this small world is a major one, so the road is major
        documents = [json.loads((d / "roads.json").read_bytes()) for d in first]
        (one,), (two,) = (found["bridges"] + found["fords"] for found in documents)
        assert set(np.unique(part)) == {0, 3, 4 if documents[0]["bridges"] else 5}
        for name in ("id", "road_ids", "world_ends", "length_m", "river_id", "river_width_m"):
            assert one[name] == two[name], name
        assert np.allclose(np.subtract(one["ends"], two["ends"]), (dx, dy), atol=0.02)
        x, y = np.mean(one["ends"], axis=0).astype(int)
        assert whole[y, x] >= 4 and read_png(first[0] / "water.png")[0][y, x] == 3
        roads_there = {record["id"]: record for record in documents[0]["roads"]}
        assert set(one["road_ids"]) <= set(roads_there) and None not in one["ground_m"]


def test_the_switch_adds_layers_and_changes_no_other(tmp_path, drawn):
    net, lines = drawn["flat"]
    world = WORLDS["flat"]
    pair, line = next(iter(lines.items()))
    region = beside(net, line[len(line) // 2])
    plain = export(tmp_path / "w", world, region, roads=False)
    before = hashes(plain)
    assert not (tmp_path / "w" / "major-roads").exists()
    added = export(tmp_path / "w", world, region)
    after = hashes(added)
    assert added != plain and hashes(plain) == before
    assert set(after) - set(before) == {"roads.json", "roads.png", "roads-preview.png"}
    for name in set(before) - {"metadata.json", "README.md"}:
        assert after[name] == before[name], name
    meta, original = (json.loads((d / "metadata.json").read_bytes()) for d in (added, plain))
    assert meta.pop("roads")["legend"] == {
        "none": 0,
        "lane": 1,
        "road": 2,
        "major": 3,
        "bridge": 4,
        "ford": 5,
    }
    omitted = [name for name in original.pop("omitted_layers") if name != "roads"]
    assert meta.pop("omitted_layers") == omitted and meta == original
    guide, old = assert_file_table(added), assert_file_table(plain)
    assert (
        "roads.png labels: 0 = none, 1 = lane, 2 = road, 3 = major, 4 = bridge, 5 = ford" in guide
        and "roads.png" not in old
    )

    mask, water = (read_png(added / name)[0] for name in ("roads.png", "water.png"))
    assert (mask == 3).any() and not np.isin(mask[water != 0], (1, 2, 3)).any()
    records = listed(added)
    names = ["flat:{1}:{2}".format(*tile) for tile in pair]
    record = next(r for r in records if r["id"] == "road:" + "/".join(names))
    assert (record["class"], record["from"], record["to"]) == ("major", *names)
    assert record["gaps"] == []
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


def test_a_lane_keeps_a_shared_ford_whatever_other_ways_are_looked_at():
    net = network(WORLDS["flat"])

    def road(points, *decks):
        points = np.asarray(points, dtype=float)
        return roads._Road([points], list(decks), [], points, [])

    x = np.arange(0.0, 400.0, 8.0)
    centre = np.array((5100.0, 5000.0))
    ford = road_water.Deck(centre + [[-4.0, 0.0], [4.0, 0.0]], centre, 8.0, "river", 1.0)
    along = np.stack((5000 + x, np.full(len(x), 5000.0)), axis=1)
    lane = road(np.concatenate((along[:30], along[29] + np.stack((0 * x, x), axis=1)[1:])), ford)
    shared = net._merged(lane, road(along, ford))
    assert net._gap(np.concatenate(shared.lines), centre).min() > ford.length_m
    assert len(shared.decks) == 1
    far = road(along + (0, 3000))
    assert len(net._merged(shared, far).decks) == 1
