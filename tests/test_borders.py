"""Countries of a saved world: capitals, growth and the world overview."""

import json
from collections import Counter

import numpy as np
import pytest
from typer.testing import CliRunner

from pixel_world import borders
from pixel_world.cli import app
from pixel_world.overview import geography_field
from pixel_world.png import read_png
from pixel_world.seeds import step_rng
from pixel_world.settlements import Settlement, Sites, _geography
from pixel_world.world import HydrologyDefinition, WorldDefinition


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
    if world.geometry == "flat":
        _neighbours_are_on_the_map(world, countries)


def _neighbours_are_on_the_map(world: WorldDefinition, countries: borders.Countries) -> None:
    """Countries that touch on a raster of the land are listed, and listed ones touch."""
    base = _geography(world).base
    size = 400
    x, y = np.meshgrid(
        (np.arange(size) + 0.5) * world.width_m / size,
        (np.arange(size) + 0.5) * world.height_m / size,
    )
    rng = step_rng(world.seed, "world.geography")
    field = geography_field(world, x.ravel(), y.ravel(), rng)
    values = borders.country_at(base, countries, base.displacement.carrier(x.ravel(), y.ravel()))
    dry = world.height_min_m + field * world.height_range_m > world.sea_level_m
    values = np.where(dry, values, 0).reshape(size, size)
    contacts = Counter()
    for a, b in ((values[1:], values[:-1]), (values[:, 1:], values[:, :-1])):
        meet = (a != b) & (a > 0) & (b > 0)
        contacts.update(zip(*np.sort(np.stack((a[meet], b[meet])), axis=0).tolist(), strict=True))
    listed = {
        (value, countries.ids.index(other) + 1)
        for value, near in enumerate(countries.neighbours, 1)
        for other in near
        if value < countries.ids.index(other) + 1
    }
    assert {pair for pair, count in contacts.items() if count > 5} <= listed
    assert listed <= set(contacts)


def test_the_line_runs_along_a_river_and_across_a_wrap_join(box_towns) -> None:
    world = _world(seed=7, width_m=128_000, height_m=128_000)
    base = _geography(world).base
    graph = borders.backbone_graph(base)
    land = np.flatnonzero(~graph.sea)
    sources = land[len(land) // 8 :: len(land) // 4].tolist()
    labels = borders.grow(graph.neighbours(), sources, [1.0] * 4).astype(np.uint8)
    a, b = graph.pairs.T
    dry = ~(graph.sea[a] | graph.sea[b])
    stretch = np.flatnonzero((labels[a] != labels[b]) & (graph.river_m > 0) & dry)
    assert len(stretch) > 20
    weights = borders.corner_weights(base.mesh.triangles, graph, labels, [])
    countries = borders.Countries(("a", "b", "c", "d"), (), ((),) * 4, labels, weights)
    ends = base.mesh.vertex_positions[graph.edges[stretch], :2]
    for share in (0.2, 0.5, 0.8):
        on = ends[:, 0] + share * (ends[:, 1] - ends[:, 0])
        along = ends[:, 1] - ends[:, 0]
        side = np.stack((-along[:, 1], along[:, 0]), axis=1)
        side /= np.linalg.norm(side, axis=1, keepdims=True)
        left = borders.country_at(base, countries, on + 2 * side)
        right = borders.country_at(base, countries, on - 2 * side)
        assert (left != right).all()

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
