"""Countries of a saved world: capitals, growth and the world overview."""

import json
from collections import Counter
from dataclasses import replace

import numpy as np
import pytest
from typer.testing import CliRunner

from pixel_world import borders
from pixel_world.cli import app
from pixel_world.overview import generate_overview
from pixel_world.png import read_png
from pixel_world.regional import Region
from pixel_world.settlements import Settlement, Sites, _geography
from pixel_world.world import HydrologyDefinition, WorldDefinition
from pixel_world.writer import create_project, load_project, project_countries, write_region


def _world(seed: int = 42, **kwargs) -> WorldDefinition:
    values = {
        "seed": seed,
        "geometry": "flat",
        "geography": "world",
        "width_m": 64_000,
        "height_m": 64_000,
        "overview_resolution": 128,
        "hydrology": HydrologyDefinition(model="hierarchical-v1"),
    }
    return WorldDefinition(**(values | kwargs))


@pytest.fixture
def box_towns(monkeypatch):
    """A town at the centre of every box. The fine search belongs to settlements and is slow."""

    def at(self, kind, tile):
        point = self.box_centre(kind, tile)
        if point is None:
            return None
        lattice = self._geo.lattice
        first, second = self._geo.base.displacement.positions(point[None])
        name = f"{lattice.faces[tile[0]]}:{tile[1]}:{tile[2]}"
        return Settlement(kind, name, True, point, float(first[0]), float(second[0]), False, 128.0)

    monkeypatch.setattr(Sites, "at", at)


def _pieces(graph: borders.Graph, labels: np.ndarray) -> dict:
    """How many connected pieces every label has on the mesh triangles."""
    near, seen, pieces = graph.neighbours(), set(), {}
    for start, label in enumerate(labels.tolist()):
        if start in seen:
            continue
        pieces[label] = pieces.get(label, 0) + 1
        seen.add(start)
        stack = [start]
        while stack:
            for other, _, _ in near[stack.pop()]:
                if other not in seen and labels[other] == label:
                    seen.add(other)
                    stack.append(other)
    return pieces


@pytest.mark.parametrize(
    ("land_km2", "towns", "count"),
    [(1000, 0, 0), (1000, 1, 1), (10, 2, 2), (80, 4, 2), (20_000, 109, 6), (3e8, 80, 48)],
)
def test_country_count(land_km2: float, towns: int, count: int) -> None:
    assert borders.country_count(land_km2, towns) == count


def test_capitals_are_shared_among_landmasses_by_area() -> None:
    size = 40
    graph = borders.Graph(
        centres=np.stack((np.arange(size) * 1000.0, np.zeros(size)), axis=1),
        edges=np.empty((0, 2), dtype=np.int64),
        area_km2=np.ones(size),
        sea=np.zeros(size, dtype=bool),
        pairs=np.empty((0, 2), dtype=np.int64),
        cost=np.empty(0),
        river_m=np.empty(0),
        channel=np.empty(0, dtype=bool),
        period_m=None,
    )
    part = np.repeat([0, 1], [30, 10])  # a mainland and an island
    at = np.arange(size)
    chosen = borders.place_capitals(graph, part, at, 4, np.random.default_rng(1))
    assert sorted(part[chosen].tolist()) == [0, 0, 0, 1]
    assert len(set(chosen)) == 4
    # A refused candidate is passed over once and another takes its place.
    asked = []
    again = borders.place_capitals(
        graph, part, at, 4, np.random.default_rng(1), lambda i: asked.append(i) or i != chosen[1]
    )
    assert len(again) == 4 and chosen[1] not in again and len(asked) == len(set(asked)) == 5
    # An island whose towns all refuse leaves its share to the mainland.
    mainland = borders.place_capitals(
        graph, part, at, 4, np.random.default_rng(1), lambda i: i < 30
    )
    assert np.bincount(part[mainland]).tolist() == [4]
    # An island with one town cannot take a second capital.
    one = np.arange(31)
    chosen = borders.place_capitals(graph, part, one, 8, np.random.default_rng(1))
    assert np.bincount(part[one[chosen]]).tolist() == [7, 1]


def test_growth_and_tidy_follow_costs_and_rivers() -> None:
    # A row of five triangles; the dearest crossing is between the third and the fourth.
    near = [[] for _ in range(5)]
    for a, cost in enumerate((1.0, 1.0, 9.0, 1.0)):
        near[a].append((a + 1, cost, 0.0))
        near[a + 1].append((a, cost, 0.0))
    assert borders.grow(near, [0, 4], [1.0, 1.0]).tolist() == [1, 1, 1, 2, 2]
    assert borders.grow(near, [], []).tolist() == [0, 0, 0, 0, 0]
    # A triangle between two of another country joins them, unless rivers part them.
    hub = [[(1, 1.0, 0.0), (2, 1.0, 0.0)], [(0, 1.0, 0.0)], [(0, 1.0, 0.0)]]
    label = np.array([1, 2, 2])
    assert borders.tidy(hub, label, set()).tolist() == [2, 2, 2]
    assert borders.tidy(hub, label, {0}).tolist() == [1, 2, 2]
    river = [[(n, cost, 10.0) for n, cost, _ in row] for row in hub]
    assert borders.tidy(river, label, set()).tolist() == [1, 2, 2]


@pytest.mark.parametrize(
    "world",
    [
        _world(),
        _world(seed=7, boundary="wrap_x", width_m=96_000, height_m=48_000),
        _world(
            geometry="sphere",
            width_m=None,
            height_m=None,
            radius_m=40_000,
            # Six faces: a coarser backbone keeps the test short.
            hydrology=HydrologyDefinition(model="hierarchical-v1", backbone_resolution=16),
        ),
    ],
    ids=["flat", "wrapped", "sphere"],
)
def test_countries_are_whole_and_hold_their_capitals(world: WorldDefinition, box_towns) -> None:
    countries = borders.world_countries(world)
    geo = _geography(world)
    base = geo.base
    graph = borders.backbone_graph(base)

    assert len(countries.ids) >= 2
    assert list(countries.ids) == sorted(countries.ids)
    for name, town in zip(countries.ids, countries.capitals, strict=True):
        assert town.major and name == f"country:{town.tile_id}"
    # Every triangle has a country and every country is one piece, across joins and cube edges.
    assert _pieces(graph, countries.labels) == dict.fromkeys(range(1, len(countries.ids) + 1), 1)
    points = np.stack([town.point for town in countries.capitals])
    carrier = base.displacement.carrier(*base.displacement.positions(points))
    values = borders.country_at(base, countries, carrier)
    assert values.tolist() == list(range(1, len(countries.ids) + 1))
    for name, near in zip(countries.ids, countries.neighbours, strict=True):
        assert all(name in countries.neighbours[countries.ids.index(other)] for other in near)
    listed = {
        (value, countries.ids.index(other) + 1)
        for value, near in enumerate(countries.neighbours, 1)
        for other in near
        if value < countries.ids.index(other) + 1
    }
    contacts = _contacts(world, countries, 512)
    assert {pair for pair, sides in contacts.items() if sides > 5} <= listed <= set(contacts)
    if world.geometry == "sphere":  # both sides of a cube edge
        z = np.linspace(-0.9, 0.9, 500)
        one, near = np.ones_like(z), np.full_like(z, 1 - 1e-9)
        a, b = (
            borders.country_at(base, countries, side / np.linalg.norm(side, axis=1)[:, None])
            for side in (np.stack((one, near, z), axis=1), np.stack((near, one, z), axis=1))
        )
        assert (a == b).all()


def _specks(values: np.ndarray) -> list[int]:
    """Sizes of the connected pieces that are not the largest of their value."""
    rows, columns = values.shape
    label, seen, pieces = values.tolist(), set(), {}
    for row in range(rows):
        for column in range(columns):
            if (row, column) in seen:
                continue
            seen.add((row, column))
            stack, size = [(row, column)], 0
            while stack:
                r, c = stack.pop()
                size += 1
                for u in range(max(r - 1, 0), min(r + 2, rows)):
                    for v in range(max(c - 1, 0), min(c + 2, columns)):
                        if (u, v) not in seen and label[u][v] == label[r][c]:
                            seen.add((u, v))
                            stack.append((u, v))
            pieces.setdefault(label[row][column], []).append(size)
    return [size for found in pieces.values() for size in sorted(found)[:-1]]


def _contacts(world: WorldDefinition, countries: borders.Countries, size: int) -> Counter:
    """How many pixel sides each pair of values shares on the map the export draws."""
    kept = {}
    generate_overview(replace(world, overview_resolution=size), kept=kept)
    base = _geography(world).base
    values = borders.border_raster(base, countries, kept["carrier"], kept["category"])
    wraps = world.geometry == "sphere" or world.boundary == "wrap_x"
    contacts = Counter()
    for axis in (0, 1):
        other = np.roll(values, 1, axis)
        meet = (values != other) & (values > 0) & (other > 0)
        if axis == 0 or not wraps:
            meet[(slice(None),) * axis + (0,)] = False
        pairs = np.sort(np.stack((values[meet], other[meet])), axis=0)
        contacts.update(zip(*pairs.tolist(), strict=True))
    return contacts


def test_neighbours_are_the_countries_that_meet_on_the_drawn_map() -> None:
    world = _world(width_m=64_000, height_m=64_000)
    base = _geography(world).base
    graph = borders.backbone_graph(base)
    # Forty small countries, some of them born at sea, give many short borders and coasts.
    sources = list(range(0, len(graph.sea), len(graph.sea) // 40))[:40]
    labels = borders.grow(graph.neighbours(), sources, [1.0] * len(sources)).astype(np.uint8)
    triangles = base.mesh.triangles
    weights = borders.corner_weights(triangles, graph, labels, sources)
    free = borders.wiggle_room(triangles, graph, labels, sources)
    countries = borders.Countries((), (), (), labels, weights, free)

    listed = borders.land_neighbours(base, countries)
    contacts = _contacts(world, countries, 1024)  # 62.5 m pixels; the line is sampled at 125 m
    # A country met only across the sea is no neighbour.
    assert listed <= set(contacts)
    # No contact longer than the sampling is left out.
    assert {pair for pair, sides in contacts.items() if sides > 2} <= listed


def test_the_line_runs_along_a_river_and_across_a_wrap_join(box_towns) -> None:
    world = _world(seed=7, width_m=128_000, height_m=128_000)
    base = _geography(world).base
    graph = borders.backbone_graph(base)
    land = np.flatnonzero(~graph.sea)
    sources = land[len(land) // 8 :: len(land) // 4].tolist()
    labels = borders.grow(graph.neighbours(), sources, [1.0] * 4).astype(np.uint8)
    a, b = graph.pairs.T
    dry = ~(graph.sea[a] | graph.sea[b])
    stretch = np.flatnonzero((labels[a] != labels[b]) & graph.channel & dry)
    assert len(stretch) > 20
    weights = borders.corner_weights(base.mesh.triangles, graph, labels, [])
    free = borders.wiggle_room(base.mesh.triangles, graph, labels, [])
    countries = borders.Countries(("a", "b", "c", "d"), (), ((),) * 4, labels, weights, free)
    ends = base.mesh.vertex_positions[graph.edges[stretch], :2]
    for share in (0.2, 0.5, 0.8):
        on = ends[:, 0] + share * (ends[:, 1] - ends[:, 0])
        along = ends[:, 1] - ends[:, 0]
        side = np.stack((-along[:, 1], along[:, 0]), axis=1)
        side /= np.linalg.norm(side, axis=1, keepdims=True)
        left = borders.country_at(base, countries, on + 2 * side)
        right = borders.country_at(base, countries, on - 2 * side)
        assert (left != right).all()

    # The wiggle moves the open-land line and leaves no specks behind.
    size = 400
    step = world.width_m / size
    x, y = np.meshgrid((np.arange(size) + 0.5) * step, (np.arange(size) + 0.5) * step)
    grid = np.stack((x.ravel(), y.ravel()), axis=1)
    values = borders.country_at(base, countries, grid)
    still = replace(countries, free=np.zeros_like(free))
    assert (values != borders.country_at(base, still, grid)).any()
    assert max(_specks(values.reshape(size, size)), default=0) <= 6

    wrapped = _world(boundary="wrap_x")
    countries = borders.world_countries(wrapped)
    base = _geography(wrapped).base
    y = np.arange(250.0, wrapped.height_m, 500.0)
    west, east = (
        borders.country_at(base, countries, np.stack((np.full(len(y), x), y), axis=1))
        for x in (0.001, wrapped.width_m - 0.001)
    )
    assert (west == east).all()


def test_overview_export(tmp_path) -> None:
    runner = CliRunner()

    def run(*args: str, ok: bool = True) -> str:
        result = runner.invoke(app, list(args))
        assert (result.exit_code == 0) == ok, result.output
        return result.output

    create = ["--seed", "42", "--geometry", "flat", "--geography", "world"]
    create += ["--width-m", "16000", "--height-m", "16000", "--overview-resolution", "128"]
    hashes = []
    for name in ("first", "second"):
        project = tmp_path / name
        run("world-create", "--project", str(project), *create, "--hydrology", "hierarchical")
        output = run("world-overview", "--project", str(project), "--borders")
        assert "capitals: 2 of 2 placed" in output
        folder = project / "overview-borders"
        hashes.append({path.name: path.read_bytes() for path in folder.iterdir()})
    assert hashes[0] == hashes[1]
    files = hashes[0]
    assert set(files) == {
        "README.md",
        "heightmap.png",
        "metadata.json",
        "borders.png",
        "borders.json",
        "borders-preview.png",
    }

    project = tmp_path / "first"
    run("world-overview", "--project", str(project))
    plain = project / "overview"
    assert (plain / "heightmap.png").read_bytes() == files["heightmap.png"]
    assert not list(plain.glob("borders*"))
    assert "borders" in json.loads((plain / "metadata.json").read_text())["omitted_layers"]
    meta = json.loads(files["metadata.json"])
    assert "borders" not in meta["omitted_layers"] and meta["borders"]["layer"] == "borders.png"

    values = read_png(project / "overview-borders" / "borders.png")[0]
    height = read_png(plain / "heightmap.png")[0]
    assert values.dtype == np.uint8 and values.shape == height.shape
    countries = json.loads(files["borders.json"])["countries"]
    assert [c["value"] for c in countries] == list(range(1, len(countries) + 1))
    assert [c["id"] for c in countries] == sorted(c["id"] for c in countries)
    assert set(np.unique(values).tolist()) == {0, *(c["value"] for c in countries)}
    assert all(c["capital"] == c["id"].replace("country", "town") for c in countries)
    # Sea, and nothing else, has no country.
    run("world-overview", "--project", str(project), "--water", "major")
    water = read_png(project / "overview-major" / "water.png")[0]
    assert ((values == 0) <= (water == 1)).all()

    run("world-overview", "--project", str(project), "--borders", ok=False)  # never replaced
    for extra in (["--biomes"], ["--water", "major"], ["--settlements"]):
        run("world-overview", "--project", str(tmp_path / "second"), "--borders", *extra, ok=False)
    dry = tmp_path / "dry"
    run("world-create", "--project", str(dry), *create)
    assert "hydrology" in run("world-overview", "--project", str(dry), "--borders", ok=False)
    assert not (dry / "overview-borders").exists()


def test_region_exports_share_the_stored_countries(tmp_path) -> None:
    runner = CliRunner()

    def run(*args: str, ok: bool = True) -> str:
        result = runner.invoke(app, list(args))
        assert (result.exit_code == 0) == ok, result.output
        return result.output

    first, second, other = (tmp_path / name for name in ("first", "second", "other"))
    create = ["--geometry", "flat", "--geography", "world", "--hydrology", "hierarchical"]
    create += ["--width-m", "16000", "--height-m", "16000", "--overview-resolution", "128"]
    for project, seed in ((first, "42"), (second, "42"), (other, "7")):
        run("world-create", "--project", str(project), "--seed", seed, *create)
    run("world-overview", "--project", str(first), "--borders")  # stores the countries
    overview = read_png(first / "overview-borders" / "borders.png")[0]
    meet = (overview[:, 1:] != overview[:, :-1]) & (overview[:, 1:] > 0) & (overview[:, :-1] > 0)
    row, column = np.argwhere(meet)[len(np.argwhere(meet)) // 2]
    left, top = (int(np.clip(125 * i - 192, 0, 16000 - 484)) for i in (column, row))
    regions = [Region(left, top, 384, 384), Region(left + 100, top + 60, 384, 384)]

    definition = load_project(first).definition
    a = [write_region(first, definition, region, borders=True) for region in regions]
    # The other order, and no overview before: the region export stores the countries itself.
    b = [write_region(second, definition, region, borders=True) for region in regions[::-1]]
    for one, two in zip(a, b[::-1], strict=True):
        assert {p.name: p.read_bytes() for p in one.iterdir()} == {
            p.name: p.read_bytes() for p in two.iterdir()
        }
    for name in ("countries.json", "labels.png"):
        assert (first / "countries" / name).read_bytes() == (
            second / "countries" / name
        ).read_bytes()
    values = [read_png(folder / "borders.png")[0] for folder in a]
    assert len(np.unique(values[0][values[0] > 0])) == 2
    assert (values[0][60:, 100:] == values[1][:-60, :-100]).all()
    records = first / "overview-borders" / "borders.json"
    assert (a[0] / "borders.json").read_bytes() == records.read_bytes()
    # Overview pixel centres are region pixel centres here (125 m apart, from 62.5 m).
    xs, ys = ([i for i in range(128) if 0 <= 62 + 125 * i - start < 384] for start in (left, top))
    pairs = [
        (values[0][62 + 125 * y - top, 62 + 125 * x - left], overview[y, x]) for y in ys for x in xs
    ]
    assert pairs and all(u == v for u, v in pairs if u and v)

    plain = write_region(first, definition, regions[0])
    for name in ("heightmap.png", "heightmap.r16", "water.png", "water.json"):
        assert (plain / name).read_bytes() == (a[0] / name).read_bytes()
    assert not list(plain.glob("borders*"))

    # A stored file of another world, or a changed one, is refused and nothing is written.
    args = ["region-export", "--x", "0", "--y", "0", "--width", "64", "--height", "64", "--borders"]
    stored = (first / "countries" / "countries.json").read_bytes()
    (first / "countries" / "countries.json").write_bytes(stored + b" ")
    refused = run(*args, "--project", str(first), ok=False)
    assert "stored countries" in refused and "delete countries/" in refused
    foreign = load_project(other).definition
    with pytest.raises(ValueError, match="world_id"):
        borders.stored_countries(foreign, json.loads(stored), np.zeros((1, 8), dtype=np.uint8))
    run(*args, "--project", str(second))


def test_a_settlement_next_to_the_line_takes_the_country_at_its_centre(box_towns) -> None:
    world = _world(seed=7, width_m=128_000, height_m=128_000)
    countries = borders.world_countries(world)
    base = _geography(world).base

    def value(x: np.ndarray, y: float) -> np.ndarray:
        carrier = base.displacement.carrier(x, np.full_like(x, y))
        return borders.country_at(base, countries, carrier)

    x = np.arange(100.0, world.width_m, 200.0)
    for y in np.arange(10_000.0, world.height_m, 10_000.0):
        step = np.flatnonzero(np.diff(value(x, y).astype(int)))
        if len(step):
            break
    west, east = x[step[0]], x[step[0] + 1]
    own = value(np.array([west]), y)[0]
    while east - west > 1:  # centres a metre apart, one on each side
        middle = (west + east) / 2
        west, east = (middle, east) if value(np.array([middle]), y)[0] == own else (west, middle)
    records = [
        {"id": name, "world": {"x_m": float(at), "y_m": float(y)}}
        for name, at in (("town:b", east), ("town:a", west))
    ]
    listed = borders.settlement_countries(base, countries, records)
    assert [entry["id"] for entry in listed] == ["town:a", "town:b"]
    assert listed[0]["country"] == countries.ids[own - 1] != listed[1]["country"]
    assert borders.settlement_countries(base, countries, []) == []


def test_on_a_sphere_every_capital_lies_in_its_own_country(box_towns) -> None:
    coarse = HydrologyDefinition(model="hierarchical-v1", backbone_resolution=16)
    size = {"width_m": None, "height_m": None, "radius_m": 40_000}
    world = _world(geometry="sphere", hydrology=coarse, **size)
    countries = borders.world_countries(world)
    records = [
        {"id": capital.settlement_id, "world": {"lon": capital.first, "lat": capital.second}}
        for capital in countries.capitals
    ]
    listed = borders.settlement_countries(_geography(world).base, countries, records)
    assert len(listed) > 2
    own = dict(zip((c.settlement_id for c in countries.capitals), countries.ids, strict=True))
    assert {entry["id"]: entry["country"] for entry in listed} == own


def test_region_exports_give_every_settlement_a_country(tmp_path) -> None:
    definition = _world(width_m=16_000, height_m=16_000, overview_resolution=128)
    first, second = tmp_path / "first", tmp_path / "second"
    for project in (first, second):
        create_project(project, definition)
    # A capital is a town, so a region around it lists at least one settlement.
    countries = project_countries(first, definition)
    capital = countries.capitals[0]
    left, top = (int(np.clip(at - 256, 0, 16_000 - 612)) for at in (capital.first, capital.second))
    regions = [Region(left, top, 512, 512), Region(left + 100, top + 60, 512, 512)]
    both = {"settlements": True, "roads": True}

    a = [write_region(first, definition, region, borders=True, **both) for region in regions]
    b = [write_region(second, definition, region, borders=True, **both) for region in regions[::-1]]
    for one, two in zip(a, b[::-1], strict=True):
        assert {p.name: p.read_bytes() for p in one.iterdir()} == {
            p.name: p.read_bytes() for p in two.iterdir()
        }

    base = _geography(definition).base
    listed = []
    for folder in a:
        records = json.loads((folder / "settlements.json").read_text())["settlements"]
        entries = json.loads((folder / "borders.json").read_text())["settlements"]
        assert [entry["id"] for entry in entries] == sorted(record["id"] for record in records)
        x, y = (np.array([r["world"][name] for r in records]) for name in ("x_m", "y_m"))
        values = borders.country_at(base, countries, base.displacement.carrier(x, y))
        of = {r["id"]: countries.ids[v - 1] for r, v in zip(records, values, strict=True)}
        assert {entry["id"]: entry["country"] for entry in entries} == of
        listed.append(of)
    assert listed[0][capital.settlement_id] == countries.ids[0]
    shared = listed[0].keys() & listed[1].keys()
    assert shared and all(listed[0][name] == listed[1][name] for name in shared)

    # The borders change no other file, and settlements change no border raster.
    plain = write_region(first, definition, regions[0], **both)
    for name in ("settlements.json", "settlements.png", "settlements-preview.png", "roads.json"):
        assert (plain / name).read_bytes() == (a[0] / name).read_bytes()
    alone = write_region(first, definition, regions[0], borders=True)
    assert "settlements" not in json.loads((alone / "borders.json").read_text())
    assert (alone / "borders.png").read_bytes() == (a[0] / "borders.png").read_bytes()
    # The capital's white centre is drawn over its country.
    record = next(
        r
        for r in json.loads((a[0] / "settlements.json").read_text())["settlements"]
        if r["id"] == capital.settlement_id
    )
    preview = read_png(a[0] / "borders-preview.png")[0]
    assert preview[record["y"], record["x"]].tolist() == [255, 255, 255]
    assert read_png(alone / "borders-preview.png")[0][record["y"], record["x"]].tolist() != [
        255,
        255,
        255,
    ]
